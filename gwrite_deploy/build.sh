#!/bin/sh
set -eu
ROOT=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
cd "$ROOT"
mkdir -p bin
g++ -std=c++17 -O2 -pthread bin/GwriteCli.cpp src/hanzi.cpp -o bin/gwrite-gcode.new
chmod 0755 bin/gwrite-gcode.new
mv bin/gwrite-gcode.new bin/gwrite-gcode
