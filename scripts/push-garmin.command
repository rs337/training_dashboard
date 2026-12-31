#!/bin/bash
# Send the latest Garmin activities from this Mac to the cloud dashboard. Double-click it in Finder.
# Also what the optional 30-minute job runs (deploy/com.robertsparks.garmin-push.plist).
# Needs DASHBOARD_URL and DASHBOARD_PUSH_TOKEN in .env: see "Laptop sync" in README.md.
export PATH="/Library/Frameworks/Python.framework/Versions/3.12/bin:$PATH"  # where uv lives
cd "$(dirname "$0")/.." || exit 1
date "+%Y-%m-%d %H:%M"
exec uv run --env-file .env python -m app.garmin push
