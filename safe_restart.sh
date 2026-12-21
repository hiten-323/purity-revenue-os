#!/bin/bash
# tech-fixes-20261115: restart only when no call is live.
# Live-call test is the same as the sanctioned safe_restart.sh (last
# "participant joined" in the voice-agent log must have an outcome after it),
# plus: no ScheduledCall row dispatching in the sidecar, and no open journal
# in ai-voice-agent/data/call_journal. Refuses (exit 3) otherwise.
# purity-api/purity-worker: same command as the sanctioned script.
# nuraveda-voice / nuraveda-voice-agent: plain "pm2 restart" (keeps the live
# env, incl. scheduler concurrency; does NOT re-read ecosystem.config.js).
L=/root/.pm2/logs/nuraveda-voice-agent-out.log
j=$(grep -n "participant joined" $L | tail -1 | cut -d: -f1); j=${j:-0}
r=$(grep -n "reportOutcome\] sidecar row close\|reportOutcome\] lead\|\[close\] disposition\|no-answer reported\\|AgentActivity mainTask: exiting" $L | tail -1 | cut -d: -f1); r=${r:-0}
if [ "$j" -gt 0 ] && [ "$r" -le "$j" ]; then
  echo "call live (joined@$j outcome@$r) $(date +%T) - NOT restarting"; exit 3
fi
# hiten-answers-20261115: also accept the agent session teardown line as the
# end of a call (test calls carry no lead id, so no reportOutcome line), and
# additionally require the sidecar queue to show nothing dispatching.
DISP=$(curl -s -m 5 http://127.0.0.1:3104/health | python3 -c "import json,sys;print(json.load(sys.stdin)[\"queue\"][\"dispatching\"])" 2>/dev/null)
if [ "$DISP" != "0" ]; then
  echo "sidecar queue dispatching=${DISP:-unknown} - a call may be live - NOT restarting"; exit 3
fi
JD=/opt/purity-revenue-os/ai-voice-agent/data/call_journal
if ls $JD/*.json >/dev/null 2>&1; then
  echo "open call journal(s) in $JD - a call may be live - NOT restarting"; ls $JD/*.json | sed 's#.*/##'; exit 3
fi
DB=/opt/purity-revenue-os/purity-revenue-os/backend/purity_beans.db
ACTIVE_DB=$(python3 - "$DB" <<'PYDB'
import sqlite3,sys
c=sqlite3.connect("file:"+sys.argv[1]+"?mode=ro",uri=True,timeout=10)
print(c.execute("SELECT COUNT(1) FROM call_results WHERE status NOT IN ('FINAL','CANCELLED')").fetchone()[0])
c.close()
PYDB
)
if [ "$ACTIVE_DB" != "0" ]; then echo "database active calls=$ACTIVE_DB - NOT restarting"; exit 3; fi
# ai-inflight3-20261116: also require an empty sidecar queue (queued=0).
QD=$(curl -s -m 5 http://127.0.0.1:3104/health | python3 -c "import json,sys;print(json.load(sys.stdin)[\"queue\"][\"queued\"])" 2>/dev/null)
if [ "$QD" != "0" ]; then
  echo "sidecar queue queued=${QD:-unknown} - NOT restarting"; exit 3
fi
WHAT=${1:-all}

if [ "$WHAT" = "preflight" ]; then echo "safe_restart preflight passed - no restart performed"; exit 0; fi
if [ "$WHAT" = "worker" ]; then
  cd /opt/purity-revenue-os/purity-revenue-os && pm2 startOrReload ecosystem.config.js --only purity-worker --update-env >/dev/null 2>&1
  sleep 4
fi
if [ "$WHAT" = "api" ]; then
  cd /opt/purity-revenue-os/purity-revenue-os && pm2 startOrReload ecosystem.config.js --only purity-api --update-env >/dev/null 2>&1
  sleep 8
  curl -fsS --max-time 5 http://127.0.0.1:8003/health >/dev/null || exit 7
fi

echo "no call live (joined@$j < outcome@$r) $(date +%T) - restarting: $WHAT"
if [ "$WHAT" = all ] || [ "$WHAT" = backend ] || [ "$WHAT" = timing ]; then
  cd /opt/purity-revenue-os/purity-revenue-os && pm2 startOrReload ecosystem.config.js --only purity-api,purity-worker --update-env >/dev/null 2>&1
fi
if [ "$WHAT" = all ] || [ "$WHAT" = voice ]; then
  pm2 restart nuraveda-voice >/dev/null 2>&1
  pm2 restart nuraveda-voice-agent >/dev/null 2>&1
fi
if [ "$WHAT" = voice-agent-env ] || [ "$WHAT" = timing ]; then
  # turn-timing-20261115: re-read the env block from ecosystem.config.js
  # (backend/.env values) for the agent worker only; scheduler untouched.
  cd /opt/purity-revenue-os/purity-revenue-os && pm2 startOrReload ecosystem.config.js --only nuraveda-voice-agent --update-env >/dev/null 2>&1
fi
if [ "$WHAT" = scheduler-env ]; then
  # ai-inflight3-20261116: re-read ecosystem.config.js env (SCHEDULER_MAX_INFLIGHT) for the scheduler only.
  cd /opt/purity-revenue-os/purity-revenue-os && pm2 startOrReload ecosystem.config.js --only nuraveda-voice --update-env >/dev/null 2>&1
fi
sleep 5
pm2 jlist | python3 -c "import json,sys;[print(p['name'],p['pm2_env']['status'],p['pm2_env']['restart_time']) for p in json.load(sys.stdin)]"
exit 0
