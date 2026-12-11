#!/usr/bin/env bash
# Capture fresh parser fixtures on the production host (scripts/capture_fixtures.py).
#
# Runs each board's spider ONCE in a one-off container of the production image,
# on COPIES of the four browser profiles (caches left out), with no sign-in,
# no Telegram (dead API URL + patched sender) and a throwaway database. It never
# touches production's volumes beyond reading them, and uses its own display
# (:98) and CDP ports (9322-9325), so a production cycle can run alongside.
#
# Raw captures land in ~/rtjobs-fixture-capture-<stamp>/raw: they hold whatever
# the pages held, so they stay on this machine. Then, from the repo:
#   python scripts/capture_fixtures.py build ~/rtjobs-fixture-capture-<stamp>/raw
#   python scripts/capture_fixtures.py check ~/rtjobs-fixture-capture-<stamp>/raw
# and grep the new markup/**/current_* files for the account e-mails before
# committing (the command is printed at the end).
#
# Usage: scripts/capture_fixtures.sh [image] [boards, comma-separated]
set -euo pipefail
cd "$(dirname "$0")/.."
image=${1:-rtjobs-scraper}
boards=${2:-wuzzuf,naukrigulf,indeed,linkedin}
stamp=$(date -u +%Y%m%d-%H%M)
work=$HOME/rtjobs-fixture-capture-$stamp
mkdir -p "$work/raw" "$work/data" "$work/profiles"
chmod 700 "$work"

# Copying takes minutes on the PC's HDD, so a cycle may start meanwhile and tar
# warns "file changed as we read it": harmless (production is only read; a copy
# may hold a cookie a few seconds older).
echo "Waiting for a quiet moment (no scrape cycle running)..."
while docker ps --format '{{.Names}}' | grep -qx rtjobs; do sleep 5; done

for volume in chrome_profile wuzzuf_profile indeed_profile naukrigulf_profile; do
    mkdir -p "$work/profiles/$volume"
    docker run --rm -v "rtjobs_${volume}:/src:ro" -v "$work/profiles/$volume:/dst" --entrypoint sh "$image" -c \
        "tar -C /src --exclude='*/Cache' --exclude='*/Code Cache' --exclude='*/GPUCache' \
             --exclude='*/Service Worker/CacheStorage' --exclude='Singleton*' -cf - . | tar -C /dst -xf -"
done
echo "Profiles copied: $(du -sh "$work/profiles" | cut -f1)"

# Only the search URLs come from .env (the same searches as production);
# credentials, Telegram and the classifier stay unset or dead.
env_file="$work/search.env"
grep -E '^[A-Z_]+_SEARCH_URL=' .env > "$env_file" || true

docker run --rm --init --network host --env-file "$env_file" \
    -e PYTHON_DOTENV_DISABLED=1 -e XVFB_DISPLAY=98 -e CHROME_DEBUG_PORT=9322 -e TZ="${TZ:-Africa/Cairo}" \
    -e TELEGRAM_TOKEN=capture -e TELEGRAM_CHAT_ID=1 -e TELEGRAM_TEST_ID=2 \
    -e TELEGRAM_API_BASE_URL=http://127.0.0.1:9 -e OPENROUTER_API_KEY= \
    -e LINKEDIN_EMAIL= -e LINKEDIN_PASSWORD= -e INDEED_EMAIL= -e INDEED_CODE_RELAY_URL= \
    -e LINKEDIN_MAX_DETAILS_PER_RUN=2 -e DATA_DIR=/w/data -e LOG_FILE= -e MARKUP_DIR=/app/markup \
    -e LINKEDIN_PROFILE_DIR=/w/profiles/chrome_profile -e WUZZUF_PROFILE_DIR=/w/profiles/wuzzuf_profile \
    -e INDEED_PROFILE_DIR=/w/profiles/indeed_profile -e NAUKRIGULF_PROFILE_DIR=/w/profiles/naukrigulf_profile \
    -v "$work:/w" -v "$PWD/scripts/capture_fixtures.py:/app/scripts/capture_fixtures.py:ro" \
    "$image" /app/docker/entrypoint.sh python scripts/capture_fixtures.py capture /w/raw "$boards"

rm -rf "$work/profiles" "$work/data"   # copies of logged-in sessions: not kept
cat "$work/raw/report.json"
echo
echo "Next: python scripts/capture_fixtures.py build $work/raw && python scripts/capture_fixtures.py check $work/raw"
echo "Then: grep -rniE \"\$(grep -E '^(LINKEDIN|INDEED)_EMAIL=' .env | cut -d= -f2- | paste -sd'|')\" markup/*/current_* markup/current_fixtures.json"
