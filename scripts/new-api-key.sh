#!/bin/bash
# Create an API key for an assistant or widget. The key stays on this machine; only its
# SHA-256 digest goes to the server (KCALLM_API_KEYS, or the SSM parameter below).
#   Usage: scripts/new-api-key.sh <name> <summary|read|write>
#   The key is saved to ~/.config/kcallm/keys/<name> (mode 600) and never printed.
set -euo pipefail
NAME="${1:?usage: new-api-key.sh <name> <summary|read|write>}"
SCOPE="${2:?usage: new-api-key.sh <name> <summary|read|write>}"
[[ "$NAME" =~ ^[a-z0-9_-]{1,32}$ ]] || { echo "Name: lowercase letters, digits, - or _"; exit 1; }
[[ "$SCOPE" == summary || "$SCOPE" == read || "$SCOPE" == write ]] || { echo "Scope must be summary, read or write"; exit 1; }

DIR="$HOME/.config/kcallm/keys"
FILE="$DIR/$NAME"
mkdir -p "$DIR" && chmod 700 "$DIR"
[ -e "$FILE" ] && { echo "$FILE already exists; delete it first to replace the key."; exit 1; }

umask 077
openssl rand -base64 32 | tr -- '+/' '-_' | tr -d '=\n' > "$FILE"
DIGEST="$(tr -d '\n' < "$FILE" | shasum -a 256 | cut -d' ' -f1)"
echo "Saved the key to $FILE"
echo "Server entry (add to KCALLM_API_KEYS, comma-separated):"
echo "$NAME:$SCOPE:$DIGEST"
