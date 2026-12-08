"""Opt-in throughput test. Shared package path must be supplied explicitly."""
import os
import sys
from pathlib import Path

import cocotb

root = Path(os.environ["PROTOCOL_BENCH_ROOT"]).resolve()
if not (root / "protocol_bench" / "simulation.py").is_file():
    raise RuntimeError("PROTOCOL_BENCH_ROOT must name the compiler checkout's benchmarks directory")
sys.path.insert(0, str(root))
from protocol_bench.simulation import run
from cocotb_tests.benchmark_adapter import Adapter


@cocotb.test()
async def throughput(dut):
    await run(dut, Adapter)
