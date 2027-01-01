#!/bin/bash
# Shows the end of a log as an annotation, so that the cause is visible without opening the job log.
python3 - "$1" <<'PY'
import re
import sys

text = open(sys.argv[1], errors="replace").read()
text = re.sub(r"dz_[\w-]+", "dz_…", text)[-3500:]
print("::error::" + text.replace("%", "%25").replace("\r", "").replace("\n", "%0A"))
PY
