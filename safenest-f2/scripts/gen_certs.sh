#!/bin/sh
# Self-signed CA and server certificate for the TLS listener (port 8883).
set -e
D=${1:-broker/certs}; HOST=${2:-localhost}
mkdir -p "$D" && cd "$D"
openssl req -x509 -newkey rsa:2048 -nodes -days 365 -subj "/CN=SafeNest demo CA" -keyout ca.key -out ca.crt
openssl req -newkey rsa:2048 -nodes -subj "/CN=$HOST" -keyout server.key -out server.csr
printf "subjectAltName=DNS:%s,DNS:localhost,IP:127.0.0.1\n" "$HOST" > san.ext
openssl x509 -req -in server.csr -CA ca.crt -CAkey ca.key -CAcreateserial -days 365 -out server.crt -extfile san.ext
echo "certs in $D; set MQTT_TLS=true MQTT_CA_FILE=$D/ca.crt and enable the 8883 listener in broker/cloud.conf"
