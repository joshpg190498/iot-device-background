#!/usr/bin/env bash
# =============================================================================
# fedsbc - device (SBC) uninstaller
#
#   sudo ./deploy/uninstall.sh            asks before deleting
#   sudo ./deploy/uninstall.sh --yes      no questions (scripts)
#
# Stops and removes the fedsbc services, deletes /opt/fedsbc (binaries, config,
# certificates, models, agent database, Python environment) and the fedsbc system
# user. The repo folder is not touched. After this, the device must enroll again:
# on the server, open its enrollment before the next install:
#   UPDATE DEVICES SET ENROLLMENT_OPEN = TRUE WHERE ID_DEVICE = '<ID>';
# =============================================================================
set -euo pipefail

PREFIX="${FEDSBC_PREFIX:-/opt/fedsbc}"
SVC_USER="fedsbc"
UNITS=(fedsbc-agent fedsbc-model-manager fedsbc-supernode)

[ "$(id -u)" -eq 0 ] || { echo "ejecutar con sudo:  sudo ./deploy/uninstall.sh" >&2; exit 1; }

if [ "${1:-}" != "--yes" ]; then
  echo "Se eliminarán los servicios fedsbc, la carpeta $PREFIX (modelos y datos incluidos)"
  echo "y el usuario de sistema $SVC_USER. El repositorio no se toca."
  read -r -p "¿Continuar? escriba SI: " answer
  [ "$answer" = "SI" ] || { echo "cancelado"; exit 0; }
fi

echo "==> Servicios"
for u in "${UNITS[@]}"; do
  systemctl disable --now "$u" >/dev/null 2>&1 || true
  rm -f "/etc/systemd/system/$u.service"
done
systemctl daemon-reload
systemctl reset-failed >/dev/null 2>&1 || true
echo "    ok  servicios detenidos y eliminados"

echo "==> Archivos"
rm -rf "$PREFIX"
echo "    ok  $PREFIX eliminado"

echo "==> Usuario"
OPERATOR="${SUDO_USER:-}"
if [ -n "$OPERATOR" ] && id -nG "$OPERATOR" 2>/dev/null | tr ' ' '\n' | grep -qx "$SVC_USER"; then
  gpasswd -d "$OPERATOR" "$SVC_USER" >/dev/null 2>&1 || true
fi
if id "$SVC_USER" >/dev/null 2>&1; then
  userdel "$SVC_USER" >/dev/null 2>&1 || true
  getent group "$SVC_USER" >/dev/null && groupdel "$SVC_USER" >/dev/null 2>&1 || true
fi
echo "    ok  usuario $SVC_USER eliminado"

echo
echo "Listo. Para instalar de nuevo: copiar los certificados de inscripción a certs/ y ejecutar"
echo "  sudo ./deploy/install.sh"
echo "(en el servidor, la inscripción del dispositivo debe estar abierta)"
