#!/bin/sh
set -eu
umask 027
cd /home/app
exec uvicorn main:app --port 8000 --workers 1 --timeout-graceful-shutdown 25 --host 0.0.0.0 --log-level info
