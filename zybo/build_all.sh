#!/bin/sh
# One-click build on Linux (source the Vivado/Vitis 2022.2 settings64.sh first)
#   source /tools/Xilinx/Vitis/2022.2/settings64.sh
#   sh zybo/build_all.sh [jobs]
set -eu
cd "$(dirname "$0")"
mkdir -p build
vivado -mode batch -nojournal -log build/vivado.log -source vivado/build_hw.tcl -tclargs "${1:-4}"
xsct vitis/build_sw.tcl
echo "done: $(pwd)/build/sd/BOOT.BIN"
