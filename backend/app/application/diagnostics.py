"""Safe exception structure, without messages, arguments, locals or request URLs."""
from pathlib import Path
import traceback


def exception_diagnostics(exc):
    chain, seen, provider = [], set(), None
    while exc is not None and id(exc) not in seen and len(chain) < 5:
        seen.add(id(exc))
        frames = []
        for frame in traceback.extract_tb(exc.__traceback__)[-8:]:
            path = Path(frame.filename)
            # Keep only a short source location; full user profile paths are unnecessary.
            parts = path.parts
            file = "/".join(parts[parts.index("app"):]) if "app" in parts else path.name
            frames.append({"file": file, "function": frame.name, "line": frame.lineno})
        chain.append({"error_type": type(exc).__name__, "frames": frames})
        if provider is None and getattr(exc, "code", None) in ("MODEL_REQUEST_INCOMPATIBLE", "MODEL_BALANCE_INSUFFICIENT"):
            provider = exc.diagnostic
        exc = exc.__cause__ or exc.__context__
    return {"exception_chain": chain, **({"provider": provider} if provider else {})}
