#!/usr/bin/env bash
# Regression test for the encrypted backup chain. Needs curl, tar, sha256sum and network access to
# GitHub (the pinned age release is downloaded). Touches nothing outside a temporary directory.
#
#   bash ops/test/age-backup.test.sh
#
# Covers: checksum-verified idempotent install; post-quantum and classic key round trips; the
# recipient preflight (also against an age too old for post-quantum keys); and backup.sh end to end
# with stubbed docker/rclone, decrypting what would have been uploaded.
set -u

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)"
OPS="$(dirname "$HERE")"
WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT

AGE_INSTALL_DIR="$WORK/bin"
# shellcheck source=../lib/age.sh
. "$OPS/lib/age.sh"

failures=0
pass() { printf 'PASS  %s\n' "$*"; }
fail() { printf 'FAIL  %s\n' "$*"; failures=$((failures + 1)); }
expect() { local label="$1"; shift; if "$@" > /dev/null 2>&1; then pass "$label"; else fail "$label"; fi; }
expect_not() { local label="$1"; shift; if "$@" > /dev/null 2>&1; then fail "$label"; else pass "$label"; fi; }

echo "== install"
install_age > "$WORK/install.log" 2>&1
expect "installs the pinned release" test "$(age_installed_version)" = "$AGE_VERSION"
expect "installs age and age-keygen" test -x "$AGE_INSTALL_DIR/age" -a -x "$AGE_INSTALL_DIR/age-keygen"
before="$(stat -c %Y "$AGE_INSTALL_DIR/age")"
sleep 1
install_age > "$WORK/again.log" 2>&1
expect "second run is a no-op" grep -q "already installed" "$WORK/again.log"
expect "second run leaves the binary untouched" test "$(stat -c %Y "$AGE_INSTALL_DIR/age")" = "$before"

arch="$(age_asset_arch)"
asset="age-v$AGE_VERSION-linux-$arch.tar.gz"
mkdir "$WORK/serve" "$WORK/tampered"
curl -fsSL -o "$WORK/serve/$asset" "https://github.com/FiloSottile/age/releases/download/v$AGE_VERSION/$asset"
expect "downloaded asset matches the pinned checksum" test "$(sha256sum "$WORK/serve/$asset" | cut -d' ' -f1)" = "$(age_expected_sha256 "$arch")"
{ cat "$WORK/serve/$asset"; printf x; } > "$WORK/tampered/$asset"
refusal="$(env AGE_INSTALL_DIR="$WORK/refused" AGE_DOWNLOAD_BASE="file://$WORK/tampered" bash -c ". '$OPS/lib/age.sh'; install_age" 2>&1)"
expect "refuses an asset whose checksum differs" grep -q "checksum mismatch" <<< "$refusal"
expect "installs nothing when the checksum differs" test ! -e "$WORK/refused/age"

AGE="$AGE_INSTALL_DIR/age"
KEYGEN="$AGE_INSTALL_DIR/age-keygen"
PATH="$AGE_INSTALL_DIR:$PATH"

echo "== key round trips"
mkdir "$WORK/payload"
printf 'ethos dump\n' > "$WORK/payload/ethos.dump"
head -c 4096 /dev/urandom > "$WORK/payload/files.tar.gz"
tar -C "$WORK" -cf "$WORK/payload.tar" payload

roundtrip() {
  local label="$1" key="$2" recipient="$3"
  "$AGE" -r "$recipient" -o "$WORK/$label.age" "$WORK/payload.tar" \
    && "$AGE" -d -i "$key" -o "$WORK/$label.out" "$WORK/$label.age" \
    && cmp -s "$WORK/payload.tar" "$WORK/$label.out"
}
"$KEYGEN" -o "$WORK/pq.key" > /dev/null 2>&1
"$KEYGEN" -pq=false -o "$WORK/classic.key" > /dev/null 2>&1
"$KEYGEN" -o "$WORK/other.key" > /dev/null 2>&1
PQ="$("$KEYGEN" -y "$WORK/pq.key")"
CLASSIC="$("$KEYGEN" -y "$WORK/classic.key")"
expect "age-keygen default is a post-quantum key" test "${PQ:0:7}" = age1pq1
expect "classic key is still supported" test "${CLASSIC:0:4}" = age1 -a "${CLASSIC:0:7}" != age1pq1
expect "post-quantum round trip" roundtrip pq "$WORK/pq.key" "$PQ"
expect "classic round trip" roundtrip classic "$WORK/classic.key" "$CLASSIC"
expect_not "another key cannot decrypt" "$AGE" -d -i "$WORK/other.key" -o /dev/null "$WORK/pq.age"
expect "fingerprint matches sha256 of age-keygen -y" \
  test "$(recipient_fingerprint "$PQ")" = "$("$KEYGEN" -y "$WORK/pq.key" | tr -d '\n' | sha256sum | cut -c1-16)"

echo "== recipient preflight"
expect "accepts a post-quantum recipient" check_age_recipient "$AGE" "$PQ"
expect "accepts a classic recipient" check_age_recipient "$AGE" "$CLASSIC"
expect_not "rejects garbage" check_age_recipient "$AGE" "not-a-recipient"
expect_not "rejects a missing executable" check_age_recipient "$WORK/nope" "$PQ"
expect_not "rejects a private key" check_age_recipient "$AGE" "$(grep AGE-SECRET-KEY "$WORK/pq.key")"
leak="$(check_age_recipient "$AGE" "not-a-recipient-zzz" 2>&1 || true)"
expect "does not echo the recipient" test "${leak#*zzz}" = "$leak"

cat > "$WORK/old-age" <<'STUB'
#!/bin/sh
echo "age: error: failed to wrap key for recipient #0: pq plugin: couldn't start plugin: exec: \"age-plugin-pq\": executable file not found in \$PATH" >&2
exit 1
STUB
chmod +x "$WORK/old-age"
expect_not "rejects an age that treats pq as a plugin" check_age_recipient "$WORK/old-age" "$PQ"
hint="$(check_age_recipient "$WORK/old-age" "$PQ" 2>&1 || true)"
expect "explains the version problem" grep -q "age >= 1.3.0" <<< "$hint"
legacy="$(type -ap age | grep -v "^$AGE_INSTALL_DIR/" | head -n 1 || true)"
if [ -n "$legacy" ] && [ "$("$legacy" --version 2> /dev/null | head -n 1)" = "1.1.1" ]; then
  expect_not "the Ubuntu 24.04 package (1.1.1) is rejected" check_age_recipient "$legacy" "$PQ"
else
  echo "SKIP  Ubuntu age 1.1.1 not present"
fi

echo "== backup.sh end to end (stubbed docker and rclone)"
STUBS="$WORK/stubs"; mkdir "$STUBS" "$WORK/files" "$WORK/remote"
printf 'upload\n' > "$WORK/files/a.txt"
cat > "$STUBS/docker" <<STUB
#!/usr/bin/env bash
echo "\$*" >> "$WORK/docker.calls"
case "\$*" in
  *pg_restore*) cat > /dev/null ;;
  *worker*) tar -C "$WORK/files" -czf - . ;;
  *pg_dump*) printf 'PGDMP-stub' ;;
esac
STUB
cat > "$STUBS/rclone" <<STUB
#!/usr/bin/env bash
case "\$1" in
  copy) cp "\$2" "$WORK/remote/" ;;
  check) cmp -s "\$3" "$WORK/remote/\$(basename "\$3")" ;;
esac
STUB
chmod +x "$STUBS/docker" "$STUBS/rclone"

run_backup() {
  env PATH="$STUBS:$PATH" BACKUP_DIR="$WORK/backups" BACKUP_AGE_BIN="$AGE" "$@" bash "$OPS/backup.sh"
}

run_backup BACKUP_AGE_RECIPIENT="$PQ" BACKUP_RCLONE_REMOTE="offsite:bucket" > "$WORK/ok.log" 2>&1
status=$?
expect "backup succeeds with a post-quantum recipient" test "$status" -eq 0
expect "log names the recipient fingerprint" grep -q "recipient $(recipient_fingerprint "$PQ")" "$WORK/ok.log"
expect "log never prints the recipient" bash -c "! grep -q '$PQ' '$WORK/ok.log'"
uploaded="$(find "$WORK/remote" -name '*.tar.age' | head -n 1)"
expect "an encrypted copy was uploaded" test -s "$uploaded"
expect "the uploaded copy decrypts and lists the backup" bash -c "'$AGE' -d -i '$WORK/pq.key' '$uploaded' | tar -tf - | grep -q ethos.dump"
mkdir "$WORK/extracted"
"$AGE" -d -i "$WORK/pq.key" "$uploaded" | tar -C "$WORK/extracted" -xf -
expect "the dump inside is the one that was taken" bash -c "cd '$WORK'/extracted/*/ && sha256sum -c SHA256SUMS"
expect "no encrypted copy is left on the host" test -z "$(find "$WORK/backups" -name '*.tar.age')"

: > "$WORK/docker.calls"
run_backup BACKUP_AGE_RECIPIENT="not-a-recipient" BACKUP_RCLONE_REMOTE="offsite:bucket" > "$WORK/bad.log" 2>&1
expect "an unusable recipient fails the run" test "$?" -ne 0
expect "it fails before any dump is taken" test ! -s "$WORK/docker.calls"
expect "the failure is recorded for the monitor" grep -q "cannot encrypt" "$WORK/backups/last-failure"

run_backup BACKUP_AGE_RECIPIENT="$(grep AGE-SECRET-KEY "$WORK/pq.key")" > "$WORK/secret.log" 2>&1
expect "a private key in BACKUP_AGE_RECIPIENT is refused" grep -q "holds a private key" "$WORK/backups/last-failure"
expect "the private key is not written to the log" bash -c "! grep -q 'AGE-SECRET-KEY' '$WORK/secret.log' '$WORK/backups/last-failure'"

: > "$WORK/docker.calls"
run_backup BACKUP_RCLONE_REMOTE="offsite:bucket" > /dev/null 2>&1
expect "an upload without a recipient is refused" test "$?" -ne 0
expect "and nothing was dumped" test ! -s "$WORK/docker.calls"

cat > "$WORK/flaky-age" <<'STUB'
#!/bin/sh
[ "$(cat)" = probe ] && exit 0
exit 1
STUB
chmod +x "$WORK/flaky-age"
run_backup BACKUP_AGE_BIN="$WORK/flaky-age" BACKUP_AGE_RECIPIENT="$PQ" > /dev/null 2>&1
expect "a failed encryption fails the run" test "$?" -ne 0
expect "and leaves no empty .tar.age behind" test -z "$(find "$WORK/backups" -name '*.tar.age')"

printf '\n%s failure(s)\n' "$failures"
exit "$failures"
