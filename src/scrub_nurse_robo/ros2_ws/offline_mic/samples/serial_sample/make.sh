#!/bin/bash

echo "Current directory: $(pwd)"
echo "Listing Makefile:"
ls -la Makefile 2>&1 || echo "No Makefile found in current directory!"

echo "=== Starting build ==="
make clean
make tool

echo "=== Build completed ==="
echo "Checking output:"
ls -la ../../bin/serial_tool_m2n 2>&1 || echo "Binary not found!"