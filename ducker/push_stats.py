"""Compatibility entry point for ducker.recording.push_stats."""
if __name__ == "__main__":
    import runpy
    runpy.run_module("ducker.recording.push_stats", run_name="__main__")
else:
    import sys
    from .recording import push_stats
    sys.modules[__name__] = push_stats
