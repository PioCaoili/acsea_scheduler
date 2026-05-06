#!/bin/sh
set -eu

AUTH_INC_PATH="/etc/nginx/conf.d/auth.inc"
HTPASSWD_PATH="/etc/nginx/.htpasswd"

if [ "${BASIC_AUTH_ENABLED:-0}" = "1" ]; then
    : "${BASIC_AUTH_USERNAME:?BASIC_AUTH_USERNAME must be set when BASIC_AUTH_ENABLED=1}"
    : "${BASIC_AUTH_PASSWORD:?BASIC_AUTH_PASSWORD must be set when BASIC_AUTH_ENABLED=1}"

    HASH="$(openssl passwd -apr1 "${BASIC_AUTH_PASSWORD}")"
    printf '%s:%s\n' "${BASIC_AUTH_USERNAME}" "${HASH}" > "${HTPASSWD_PATH}"
    chmod 644 "${HTPASSWD_PATH}"

    cat > "${AUTH_INC_PATH}" <<'EOF'
auth_basic "Restricted";
auth_basic_user_file /etc/nginx/.htpasswd;
EOF
else
    : > "${AUTH_INC_PATH}"
    rm -f "${HTPASSWD_PATH}"
fi