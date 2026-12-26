"""Runs ONE script in its own Python process (started by app.services.scripting.runner). Not imported by Forge itself."""
import os
import sys
import traceback

lib = os.environ.get("FORGE_LIB")
if lib and lib not in sys.path:
    sys.path.insert(0, lib)
import forge  # noqa: E402

code = 0
ns = {"__name__": "__main__", "forge": forge}
for k in ("assets", "projects", "products", "filaments", "printers", "queue", "files", "sql", "log", "progress", "table", "dry_run"):
    ns[k] = getattr(forge, k)
with open(sys.argv[1], encoding="utf-8") as f:
    source = f.read()
try:
    exec(compile(source, "<script>", "exec"), ns)
except SystemExit:
    pass
except BaseException as exc:                                    # the script's own error, shown against its own line
    code = 1
    tb = traceback.extract_tb(exc.__traceback__)
    line = next((fr.lineno for fr in reversed(tb) if fr.filename == "<script>"), None)
    src_lines = source.splitlines()
    if isinstance(exc, forge.ForgeError):
        print(f"Forge stopped the script: {exc}" + (f" (line {line})" if line else ""))
    else:
        print("".join(traceback.format_exception_only(type(exc), exc)).rstrip() + (f"   <- line {line}: {src_lines[line - 1].strip()}" if line and line <= len(src_lines) else ""))
    print(forge.MARK + __import__("json").dumps({"type": "error", "line": line, "message": str(exc)[:500], "kind": type(exc).__name__}), flush=True)
try:
    forge._finish()
except Exception as exc:
    print(f"Forge could not send the last actions: {exc}")
    code = code or 1
sys.stdout.flush()
sys.exit(code)
