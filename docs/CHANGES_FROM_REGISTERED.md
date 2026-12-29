# Changes from the registered code

The harness of the timing run is the tag `registered-harness`. Its tree hash is
`8898f85b244549fc96e30bc014efbdd20401c086` and its code identifier is
`c2ac30752d19fdc0bb51e2e4d5e66adc3ef4902fd71633c05f3eb0594cd68b85` (`docs/prereg/REGISTERED_CODE_ID`).

The head of this repository differs from it in two default values and in one host name in a comment. Nothing else under `harness/` changed.

    git diff registered-harness HEAD -- harness

```diff
diff --git a/harness/engines/ch_e.py b/harness/engines/ch_e.py
index ee416c5..28b912a 100644
--- a/harness/engines/ch_e.py
+++ b/harness/engines/ch_e.py
@@ -15,7 +15,7 @@ import clickhouse_connect
 from . import settings
 from .base import CLICKHOUSE, Engine
 
-CH_BIN = os.environ.get("CLICKHOUSE_BIN", "<absolute path in a home directory>")
+CH_BIN = os.environ.get("CLICKHOUSE_BIN", "clickhouse")
 HTTP_PORT = int(os.environ.get("CH_HTTP_PORT", "18123"))
 TCP_PORT = int(os.environ.get("CH_TCP_PORT", "19000"))
 
diff --git a/harness/ingest/sources.py b/harness/ingest/sources.py
index 40b7da3..e11abf9 100644
--- a/harness/ingest/sources.py
+++ b/harness/ingest/sources.py
@@ -16,7 +16,7 @@ import pyarrow.parquet as pq
 from .common import (StepBuilder, command_of_ai_text, dumps, make_run, openai_messages_to_steps,
                      text_of)
 
-DATA_ROOT = os.environ.get("TRAJ_DATA_ROOT", "<absolute path in a home directory>")
+DATA_ROOT = os.environ.get("TRAJ_DATA_ROOT", "raw")
 
 SOURCES = {
     # name: (agent_type, framework)
```

At the head, `git rev-parse HEAD:harness` gives `6107d12fd5275cf47d03326962b0c91f3e7dac83` and `python3 -m harness.codeid` gives
`8c7993a1ee3d15aa39f6cac6ca233e8c01cf5684faac887582c99d645aa9df02`. This value differs from the registered identifier. The registered-run guard compares the two,
so `scripts/make_replication_a0.py` writes the new identifier for a rerun (README, section "Rerun on another host").
To work with the registered identifier, use a worktree of the tag (README, section "Code identity").

The diff above leaves out the host name: it is in the first comment line of `harness/hostguard.py`. It changes no code.
