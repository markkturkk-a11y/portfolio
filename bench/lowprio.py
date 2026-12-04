"""Run a benchmark script at BELOW_NORMAL priority (live trading bots share this machine).
    python bench/lowprio.py bench/run_ml.py --run run1"""
import ctypes
import runpy
import sys

if sys.platform == "win32":
    k32 = ctypes.windll.kernel32
    # Typed on purpose: untyped, the 64-bit pseudo-handle is truncated and the call fails silently (DEVIATIONS R13).
    k32.GetCurrentProcess.restype = ctypes.c_void_p
    k32.SetPriorityClass.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
    if not k32.SetPriorityClass(k32.GetCurrentProcess(), 0x4000):
        print("lowprio: could not lower the process priority", file=sys.stderr)
script, sys.argv = sys.argv[1], sys.argv[1:]
runpy.run_path(script, run_name="__main__")
