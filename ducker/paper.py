"""Compatibility entry point for ducker.simulator.paper."""
if __name__ == "__main__":
    import runpy
    runpy.run_module("ducker.simulator.paper", run_name="__main__")
else:
    import sys
    from .simulator import paper
    sys.modules[__name__] = paper
