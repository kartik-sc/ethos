#!/usr/bin/env bash
# Sourced by bootstrap.sh, backup.sh and the tests. Pins the age release used for off-server backups.
#
# age 1.3 introduced post-quantum recipients (age1pq1...). Older releases, including the 1.1.1
# package in Ubuntu 24.04, mistake them for a plugin and fail with "age-plugin-pq not found".
# Release assets: https://github.com/FiloSottile/age/releases (digests match the GitHub API).

AGE_VERSION=1.4.0
AGE_SHA256_AMD64=63d2f666efd5456eff86c956449ecb322f2b6eb6c5a5af4714ebb318650867cd
AGE_SHA256_ARM64=2d6f8a8c3eb30f365103993601a71fce71e57eeccf6a4c43c42192f899eab436
AGE_INSTALL_DIR="${AGE_INSTALL_DIR:-/usr/local/bin}"
AGE_BINARIES=(age age-keygen)

age_asset_arch() {
  case "$(uname -m)" in
    x86_64 | amd64) echo amd64 ;;
    aarch64 | arm64) echo arm64 ;;
    *) echo "unsupported CPU architecture $(uname -m)" >&2; return 1 ;;
  esac
}

age_expected_sha256() {
  case "$1" in
    amd64) echo "$AGE_SHA256_AMD64" ;;
    arm64) echo "$AGE_SHA256_ARM64" ;;
    *) return 1 ;;
  esac
}

age_installed_version() {
  "$AGE_INSTALL_DIR/age" --version 2> /dev/null | head -n 1 | sed 's/^v//'
}

# Downloads the pinned release, refuses it unless the SHA-256 matches, then installs the binaries.
# Does nothing when the pinned version is already in place. AGE_DOWNLOAD_BASE overrides the origin
# so tests can serve a copy; the checksum still has to match.
install_age() {
  if [ "$(age_installed_version)" = "$AGE_VERSION" ]; then
    echo "age $AGE_VERSION already installed in $AGE_INSTALL_DIR"
    return 0
  fi
  local arch expected base asset work
  arch="$(age_asset_arch)" || return 1
  expected="$(age_expected_sha256 "$arch")"
  base="${AGE_DOWNLOAD_BASE:-https://github.com/FiloSottile/age/releases/download/v$AGE_VERSION}"
  asset="age-v$AGE_VERSION-linux-$arch.tar.gz"
  work="$(mktemp -d)"
  if ! curl -fsSL --retry 3 -o "$work/$asset" "$base/$asset"; then
    rm -rf "$work"; echo "could not download $asset" >&2; return 1
  fi
  if [ "$(sha256sum "$work/$asset" | cut -d' ' -f1)" != "$expected" ]; then
    rm -rf "$work"; echo "checksum mismatch for $asset; refusing to install" >&2; return 1
  fi
  tar -xzf "$work/$asset" -C "$work"
  install -d "$AGE_INSTALL_DIR"
  local name
  for name in "${AGE_BINARIES[@]}"; do
    install -m 0755 "$work/age/$name" "$AGE_INSTALL_DIR/$name"
  done
  rm -rf "$work"
  echo "installed age $(age_installed_version) in $AGE_INSTALL_DIR"
}

# First 16 hex characters of the SHA-256 of the exact recipient string. The same value is printed
# by `age-keygen -y key | sha256sum`, so it identifies a key pair without revealing anything.
recipient_fingerprint() {
  printf '%s' "$1" | sha256sum | cut -c1-16
}

# Proves that the age binary can encrypt to the recipient before any data is dumped. Prints
# nothing but the verdict, never the recipient or the encrypted bytes.
check_age_recipient() {
  local bin="$1" recipient="$2" error
  if ! command -v "$bin" > /dev/null 2>&1; then
    echo "age executable '$bin' not found" >&2; return 1
  fi
  if ! error="$(printf probe | "$bin" -r "$recipient" 2>&1 > /dev/null)"; then
    echo "age ($("$bin" --version 2> /dev/null | head -n 1)) cannot encrypt to the configured recipient" >&2
    case "$error" in
      *plugin*) echo "it treats the recipient as a plugin key; install age >= 1.3.0 (ops/provision/bootstrap.sh)" >&2 ;;
      *) echo "check BACKUP_AGE_RECIPIENT: it must be a public key printed by age-keygen -y" >&2 ;;
    esac
    return 1
  fi
}
