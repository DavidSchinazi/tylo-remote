"""PlatformIO pre-script for `pio test -e native`: turns the shared protocol vectors into a C header."""

import json
import pathlib

Import("env")  # noqa: F821

fw = pathlib.Path(env.subst("$PROJECT_DIR"))  # noqa: F821
vectors = json.loads((fw.parent / "python" / "tests" / "vectors" / "protocol.json").read_text())
lines = ["// Generated from python/tests/vectors/protocol.json by test/gen_vectors.py.", "#pragma once", ""]
for name, hexstr in vectors["client"].items():
    lines.append(f'static const char* kVec_{name} = "{hexstr}";')
for name, entry in vectors["panel"].items():
    lines.append(f'static const char* kPanel_{name} = "{entry["hex"]}";')
out = fw / "test" / "test_protocol" / "vectors.h"
text = "\n".join(lines) + "\n"
if not out.exists() or out.read_text() != text:
    out.write_text(text)
