#!/usr/bin/env bash
# Restore the golden snapshot. Run before every task.
exec "$(dirname "$0")/restore.sh" golden
