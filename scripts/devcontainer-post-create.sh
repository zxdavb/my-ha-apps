#!/usr/bin/env bash
# Runs once after the dev container is (re)built: installs the dev toolchain.
# Safe to re-run by hand: bash scripts/devcontainer-post-create.sh
set -euo pipefail

PYTHON_VERSION="${PYTHON_VERSION:-3.13}"
HADOLINT_VERSION="${HADOLINT_VERSION:-v2.12.0}"
LOCAL_BIN="${HOME}/.local/bin"
mkdir -p "${LOCAL_BIN}"
export PATH="${LOCAL_BIN}:${PATH}"

echo "==> Fixing ownership of the Claude config volume"
sudo chown -R "$(id -u):$(id -g)" "${HOME}/.claude-config"

echo "==> Installing OS packages"
sudo apt-get update -qq
sudo apt-get install -y -qq --no-install-recommends gh jq shellcheck

echo "==> Installing uv"
if ! command -v uv >/dev/null 2>&1; then
  curl -LsSf https://astral.sh/uv/install.sh | env UV_NO_MODIFY_PATH=1 sh
else
  uv self update || true
fi

echo "==> Installing Python ${PYTHON_VERSION} (as default python/python3)"
uv python install --default "${PYTHON_VERSION}" \
  || uv python install --preview --default "${PYTHON_VERSION}"

echo "==> Installing Python CLI tools"
for tool in ruff mypy pre-commit yamllint; do
  uv tool install --upgrade "${tool}"
done

echo "==> Installing hadolint (${HADOLINT_VERSION})"
curl -fsSL -o "${LOCAL_BIN}/hadolint" \
  "https://github.com/hadolint/hadolint/releases/download/${HADOLINT_VERSION}/hadolint-Linux-x86_64"
chmod +x "${LOCAL_BIN}/hadolint"

echo "==> Done:"
for cmd in uv python3 ruff mypy pre-commit yamllint hadolint shellcheck gh; do
  printf '  %-11s %s\n' "${cmd}" "$(command -v "${cmd}" || echo MISSING)"
done
