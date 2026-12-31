"""Compatibility entry point for ducker.recording.ndx."""
if __name__ == "__main__":
    import runpy
    runpy.run_module("ducker.recording.ndx", run_name="__main__")
else:
    import sys
    from .recording import ndx
    sys.modules[__name__] = ndx
