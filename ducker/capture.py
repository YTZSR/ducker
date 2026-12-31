"""Compatibility entry point for ducker.recording.capture."""
if __name__ == "__main__":
    import runpy
    runpy.run_module("ducker.recording.capture", run_name="__main__")
else:
    import sys
    from .recording import capture
    sys.modules[__name__] = capture
