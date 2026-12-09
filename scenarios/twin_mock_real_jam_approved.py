"""Run a real jam, let the mock Brain ask the mock Guardian, and leave one merged three-layer log.

The mock Brain starts a real jam, sees it, asks the mock Guardian for a signed token, gets an approval, and
sends the action to the live Twin. The script resets the Twin, runs the mock, waits three ticks, merges the
Twin's, Guardian's and Brain's part files, and checks all three layers are in the merged log.

The Twin must already be running from the twin/ folder. Get the scenario key into the environment (the
value is never printed):

    export TWIN_KEY_SCENARIO=$(grep '^TWIN_KEY_SCENARIO=' twin/.env | cut -d= -f2-)

Old log files with the same run id make the script refuse before it resets anything: move the old files in
twin/run-logs/ and logs/ away first.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from twin_mock_lib import main  # noqa: E402

raise SystemExit(main("real_jam_approved"))
