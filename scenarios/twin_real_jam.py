"""Start one real traffic jam in the Twin, wait for it to end, and leave one merged log.

The script resets the Twin, starts the real_jam scenario with the shared presets, waits until
the jam's end tick has passed, merges the Twin's part file, and checks the merged log.

The Twin must already be running from the twin/ folder. Get the key into the environment
(the value is never printed):

    export TWIN_KEY_SCENARIO=$(grep '^TWIN_KEY_SCENARIO=' twin/.env | cut -d= -f2-)

Old log files with the same run id make the script refuse before it resets anything: move the
old files in twin/run-logs/ and logs/ away first.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from twin_trigger_lib import main  # noqa: E402

raise SystemExit(main("real_jam"))
