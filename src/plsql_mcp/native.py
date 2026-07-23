"""Fast native (Java) extraction backend.

Parsing the large PL/SQL grammar with the ANTLR *Python* runtime is slow
(~1-20s/file cold). The Java runtime does the same in milliseconds, so we run
parsing + extraction in a bundled Java tool (``native/plsql-extractor.jar``) and
consume its JSON here. Python still owns preprocessing and everything above
extraction (project index, cache, server).

Protocol (one JVM invocation handles the whole batch): for each file we write
``"<byteLen>\\t<key>\\n"`` then the preprocessed UTF-8 source to the tool's
stdin; it writes one ``{"path":<key>,"unit":{...}}`` JSON line per file to
stdout.

If Java or the jar is unavailable, :func:`available` returns False and callers
fall back to the pure-Python extractor.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess

_JAR = os.environ.get("PLSQL_EXTRACTOR_JAR") or os.path.join(
    os.path.dirname(os.path.dirname(os.path.dirname(__file__))), "native", "plsql-extractor.jar"
)
_JAVA = os.environ.get("JAVA", "java")
_JAVA_OPTS = os.environ.get("PLSQL_JAVA_OPTS", "").split()


def available() -> bool:
    return os.path.isfile(_JAR) and shutil.which(_JAVA) is not None


def extract_sources(sources: dict[str, str], timeout: float = 600.0) -> dict[str, dict]:
    """Parse+extract already-preprocessed sources in one JVM run.

    ``sources`` maps a key (usually a file path) to its preprocessed PL/SQL text.
    Returns key -> unit dict (the raw structural JSON, ready for
    ``cache._unit_from_json``). Keys that failed to parse map to an empty unit.
    """
    if not sources:
        return {}
    payload = bytearray()
    for key, src in sources.items():
        b = src.encode("utf-8")
        payload += f"{len(b)}\t{key}\n".encode("utf-8")
        payload += b
    proc = subprocess.run(
        [_JAVA, *_JAVA_OPTS, "-jar", _JAR],
        input=bytes(payload),
        capture_output=True,
        timeout=timeout,
    )
    if proc.returncode != 0:
        raise RuntimeError(
            f"native extractor failed (rc={proc.returncode}): "
            + proc.stderr.decode("utf-8", "ignore")[:500]
        )
    out: dict[str, dict] = {}
    for line in proc.stdout.decode("utf-8", "ignore").splitlines():
        line = line.strip()
        if not line:
            continue
        rec = json.loads(line)
        out[rec["path"]] = rec["unit"]
    return out
