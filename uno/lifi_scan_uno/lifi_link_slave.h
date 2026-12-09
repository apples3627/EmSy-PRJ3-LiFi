#pragma once
// lifi_link_slave.h - Uno measurement stream -> Nucleo (SPI slave 35 B chunks + I2C slave 0x42 status)
//
// Every measured cell becomes one 4-byte record (no map is built on the Uno). The Nucleo reads the
// records in order and forwards them over the laser link; the Zybo estimates height per record (CNN).
//
//   record 4 B     : x | y<<4, ADC lo, ADC hi (0..1023), scan number (+1 at every scan start)
//   record number n: 16-bit running count of records since boot (record n is the n-th measurement)
//   SPI chunk 35 B : 0x5C | count | payload 32 B | sum(bytes 1..33)
//                    payload = first_n lo, first_n hi, count (0..7), boot | 7 records x 4 B (unused = 0xFF)
//                    boot = boot counter (EEPROM): record numbers restart at 0 after a reset, the Zybo
//                    sees the new boot value and does not drop them as repeats
//                    0x5C marks the measurement-stream Uno (picture Uno 0x5A, old map scanner 0x5B).
//   SPI MOSI       : byte 0 = 0x80 | (n & 0x7F) -> start this chunk at record n (the newest record whose
//                    low 7 bits match, within the ring). Reading does not consume records, so a retry
//                    with the same byte 0 gets the same records again.
//                    byte 1 = 0x40|a   -> scan command a: 0 stop, 1 one scan, 2 continuous (0 = none)
//                    byte 1 = 0x48, byte 2 = D5 deg, byte 3 = D6 deg (0..180) -> move servos
//                    byte 1 = 0x49, bytes 2..5 = D5 start, D5 end, D6 start, D6 end (deg) -> scan range
//   I2C read  4 B  : 0xC3, 0x82 (bit7 scanner, bit1 measurement stream), scan number & 0x7F, newest n & 0xFF
//   I2C write 2 B  : 0x05 SCAN arg: 0 stop, 1 one scan, 2 continuous
//
// Bytes are produced one at a time inside the SPI interrupt (about 2 us each), so the servo
// pulse ISR (Timer1) is never blocked for long. A record is written completely before the
// record count is advanced (linkPush), so the ISR never sends a half-written record.
//
// Pins: D10 SS (PB2), D11 MOSI, D12 MISO, D13 SCK, A4 SDA, A5 SCL
// Include after register_freertos.h, in ONE translation unit only (defines ISR vectors).

#define LINK_I2C_ADDR 0x42
#define LINK_CHUNK_LEN 35
#define LINK_MARK 0x5C
#define LINK_RING 64          // records kept (256 B)
#define LINK_SERVE 56         // serve only records at most this old (the ring slot is not reused mid-chunk)
#define LINK_PER_CHUNK 7

static volatile uint8_t linkSeq;               // scan number, +1 at every scan start
static uint8_t linkBoot;                       // boot counter (set once in setup)
static volatile uint16_t linkWritten;          // records written since boot (next record number)
static uint8_t linkRec[LINK_RING][4];
static volatile uint8_t linkPos;               // bytes clocked out in this SS window
static volatile uint8_t linkSum;
static volatile uint16_t linkStart;            // first record of the chunk being sent
static volatile uint8_t linkCount;             // records in the chunk being sent
static volatile uint16_t linkChunks, linkShort, linkI2c;
static volatile uint8_t linkScanReq = 0xFF;    // 0xFF none, else scan command (read by the scan task)
static volatile uint8_t linkServoA, linkServoB, linkServoReq;  // PC angle request (degrees)
static volatile uint8_t linkRange[4], linkRangeReq;              // PC scan range (degrees)
static volatile uint8_t linkPend;              // 0x48 / 0x49 parameter command in progress

// Choose the chunk start from the requested low 7 bits (ISR context).
static void linkSelect(uint8_t want7) {
    uint16_t w = linkWritten;
    uint16_t oldest = (w > LINK_SERVE) ? (uint16_t)(w - LINK_SERVE) : 0;
    uint16_t cand = (uint16_t)((w & ~0x7Fu) | want7);
    if (cand > w) cand = (uint16_t)(cand - 128u);
    if ((uint16_t)(w - cand) > (uint16_t)(w - oldest)) cand = oldest;  // too old / Uno rebooted: oldest kept
    uint16_t avail = (uint16_t)(w - cand);
    linkStart = cand;
    linkCount = (uint8_t)(avail > LINK_PER_CHUNK ? LINK_PER_CHUNK : avail);
}

static uint8_t linkByte(uint8_t p) {
    if (p == 1) return linkCount;
    uint8_t i = p - 2;  // payload byte 0..31
    switch (i) {
    case 0: return (uint8_t)linkStart;
    case 1: return (uint8_t)(linkStart >> 8);
    case 2: return linkCount;
    case 3: return linkBoot;
    default: {
        uint8_t k = (uint8_t)((i - 4) >> 2);
        if (k >= linkCount) return 0xFF;
        return linkRec[(uint8_t)(linkStart + k) & (LINK_RING - 1)][(i - 4) & 3];
    }
    }
}

// Restart the chunk. Call with interrupts disabled (ISR or ATOMIC_BLOCK).
static void linkRestart() {
    linkPos = 0;
    linkPend = 0;  // a parameter command never continues into the next chunk
    linkSum = 0;
    SPDR = LINK_MARK;  // first byte is ready before SS goes low
}

ISR(SPI_STC_vect) {
    uint8_t rx = SPDR;  // byte just received from the Nucleo (MOSI)
    uint8_t p = linkPos + 1;
    linkPos = p;
    uint8_t v;
    if (p == 1) {
        if (rx & 0x80) linkSelect(rx & 0x7F);
        else linkSelect((uint8_t)(linkStart + linkCount) & 0x7F);  // no request: continue after the last chunk
    } else if (p == 2) {
        linkPend = (rx == 0x48 || rx == 0x49) ? rx : 0;
        if ((rx & 0xC0) == 0x40 && (rx & 0x3F) <= 2) linkScanReq = rx & 0x3F;  // scan command
    } else if (linkPend == 0x48 && p <= 4) {  // servo angles
        if (p == 3) linkServoA = rx;
        else {
            linkServoB = rx;
            linkPend = 0;
            linkServoReq = 1;
        }
    } else if (linkPend == 0x49 && p <= 6) {  // scan range
        linkRange[p - 3] = rx;
        if (p == 6) {
            linkPend = 0;
            linkRangeReq = 1;
        }
    }
    if (p < LINK_CHUNK_LEN - 1) {
        v = linkByte(p);
        linkSum += v;
    } else if (p == LINK_CHUNK_LEN - 1) {
        v = linkSum;
    } else {
        v = 0x00;
    }
    SPDR = v;
}

// SS (D10 = PB2) rising edge = end of one chunk read
ISR(PCINT0_vect) {
    if (!(PINB & _BV(PB2))) return;
    if (linkPos >= LINK_CHUNK_LEN) ++linkChunks;
    else ++linkShort;  // aborted read (the Nucleo asks again with the same record number)
    linkRestart();
}

static volatile uint8_t i2cRx[4], i2cRxN, i2cTx[4], i2cTxI;
static uint8_t linkTwiErr;

#define LINK_TWCR_ACK (_BV(TWINT) | _BV(TWEA) | _BV(TWEN) | _BV(TWIE))

ISR(TWI_vect) {
    switch (TWSR & 0xF8) {
    case 0x60:
    case 0x68:
        i2cRxN = 0;
        break;
    case 0x80:
        if (i2cRxN < sizeof i2cRx) i2cRx[i2cRxN++] = TWDR;
        break;
    case 0xA0:  // STOP: apply the command
        if (i2cRxN >= 2 && i2cRx[0] == 0x05 && i2cRx[1] <= 2) linkScanReq = i2cRx[1];  // SCAN request
        i2cRxN = 0;
        break;
    case 0xA8:
    case 0xB0:
        i2cTx[0] = 0xC3;
        i2cTx[1] = 0x82;  // bit7 scanner, bit1 measurement stream
        i2cTx[2] = linkSeq & 0x7F;
        i2cTx[3] = (uint8_t)linkWritten;
        i2cTxI = 0;
        ++linkI2c;
        // fallthrough
    case 0xB8:
        TWDR = (i2cTxI < sizeof i2cTx) ? i2cTx[i2cTxI++] : 0xFF;
        break;
    case 0x00:  // bus error: release the bus; reset TWI if it keeps happening (stuck/noisy lines)
        if (++linkTwiErr > 20) {
            TWCR = 0;
            linkTwiErr = 0;
        }
        TWCR = LINK_TWCR_ACK | _BV(TWSTO);
        return;
    default:
        break;
    }
    TWCR = LINK_TWCR_ACK;
}

static void linkSlaveInit(uint8_t boot) {
    linkBoot = boot;
    ATOMIC_BLOCK(ATOMIC_RESTORESTATE) {
        // SPI slave: MISO output, SS/MOSI/SCK inputs (PB0 laser output is left alone)
        DDRB = (DDRB & ~(_BV(PB2) | _BV(PB3) | _BV(PB5))) | _BV(PB4);
        PORTB |= _BV(PB2);  // SS pull-up: deselected while the Nucleo is off
        SPCR = _BV(SPE) | _BV(SPIE);
        linkRestart();
        PCICR |= _BV(PCIE0);
        PCMSK0 = _BV(PCINT2);
        // TWI slave. Internal pull-ups ON: with A4/A5 unconnected (SPI-only wiring) floating lines
        // cause TWI bus-error interrupts without end and the sketch stops.
        PORTC |= _BV(PC4) | _BV(PC5);
        TWAR = (LINK_I2C_ADDR << 1);
        TWCR = LINK_TWCR_ACK;
    }
}

// Take the pending scan request from the Nucleo (0xFF = none).
static uint8_t linkTakeScanReq() {
    uint8_t r;
    ATOMIC_BLOCK(ATOMIC_RESTORESTATE) {
        r = linkScanReq;
        linkScanReq = 0xFF;
    }
    return r;
}

// New scan: bump the scan number (the Zybo starts a new height map when it changes).
static void linkNewScan() {
    ATOMIC_BLOCK(ATOMIC_RESTORESTATE) { ++linkSeq; }
}

// One measured cell -> next record. The record is complete before linkWritten advances.
static void linkPush(uint8_t col, uint8_t row, uint16_t adc) {
    uint8_t *r = linkRec[(uint8_t)linkWritten & (LINK_RING - 1)];
    r[0] = (uint8_t)((col & 0x0F) | (row << 4));
    r[1] = (uint8_t)adc;
    r[2] = (uint8_t)(adc >> 8);
    r[3] = linkSeq;
    ATOMIC_BLOCK(ATOMIC_RESTORESTATE) { ++linkWritten; }
}
