#!/bin/sh
# Koleksiyonlar açıkken kilitlidir, bu yüzden servis birkaç saniye durdurulur.
set -eu
umask 077
hedef=/var/backups/anki-multiuser
mkdir -p "$hedef"
gecici="$hedef/.yarim.tgz"
# hata olsa da servis geri açılır
trap 'systemctl start anki-multiuser' EXIT
systemctl stop anki-multiuser
tar czf "$gecici" -C /var/lib anki-multiuser
tar tzf "$gecici" > /dev/null
mv "$gecici" "$hedef/anki-multiuser-$(date +%Y%m%d-%H%M%S).tgz"
find "$hedef" -name 'anki-multiuser-*.tgz' -mtime +14 -delete
