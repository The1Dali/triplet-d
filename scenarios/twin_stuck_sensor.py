"""Make one water level sensor repeat its last value in the Twin, wait for it to end, and leave one merged log.

The script resets the Twin and starts the stuck_sensor scenario with the shared presets: the
water level sensor WAT-02.water_level repeats its last value instead of sending new readings. It
then waits until the scenario's end tick has passed, merges the Twin's part file, and checks the
merged log. The run takes about 35 s.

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

raise SystemExit(main("stuck_sensor"))
