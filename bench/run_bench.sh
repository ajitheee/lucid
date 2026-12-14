#!/usr/bin/env bash
# Run personal-agent-bench with Lucid inside WSL Ubuntu (after bench/wsl_setup.sh), as root:
#   LUCID_SRC=/mnt/c/.../lucid bash run_bench.sh <job-name> [harbor args...]
# e.g. smoke test:  run_bench.sh smoke -i pay-rent -n 1 -k 1
#      public set:  run_bench.sh public -n 3 -k 1
# Reads OPENAI_API_KEY and OPENAI_MODEL from $LUCID_SRC/.env, never prints the key, and
# redacts it from the log. Writes /root/<job>.log and touches /root/<job>.done at the end.
: "${LUCID_SRC:?set LUCID_SRC to the lucid folder (a /mnt/c/... path)}"
JOB="$1"; shift
getenv() { grep -m1 "^$1=" "$LUCID_SRC/.env" | cut -d= -f2- | tr -d "\r\"'"; }
export OPENAI_API_KEY="$(getenv OPENAI_API_KEY)"
export OPENAI_MODEL="$(getenv OPENAI_MODEL)"
export PATH=/root/.local/bin:$PATH
export PYTHONPATH=/root/lucid:/root/personal-agent-bench
redact() { while IFS= read -r l; do printf '%s\n' "${l//"$OPENAI_API_KEY"/[REDACTED]}"; done; }
cd /root/personal-agent-bench
rm -f "/root/$JOB.done"
{
  echo "key set: ${#OPENAI_API_KEY} chars; model: $OPENAI_MODEL; start: $(date -Is)"
  harbor run -p tasks -a bench.harbor:LucidAgent -m "openai/$OPENAI_MODEL" -y -o jobs --job-name "$JOB" "$@" 2>&1
  echo "harbor exit: $?  end: $(date -Is)"
} | redact > "/root/$JOB.log"
touch "/root/$JOB.done"
