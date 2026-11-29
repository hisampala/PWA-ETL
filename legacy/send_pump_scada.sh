#!/bin/bash

TOPIC="scada/plant1/pump01/telemetry"

while true; do
  # สุ่มสถานะ (โอกาส 90% RUNNING, 10% FAULT)
  RAND_STATUS=$((RANDOM % 10))
  
  if [ "$RAND_STATUS" -eq 0 ]; then
    STATUS="FAULT"
    ALARM="OVER_TEMP"
    PRESSURE=$(awk -v r=$RANDOM 'BEGIN{printf "%.2f", 0.5 + (r % 100)/100}')
    FLOW=$(awk -v r=$RANDOM 'BEGIN{printf "%.1f", 10 + (r % 300)/10}')
    TEMP=$(awk -v r=$RANDOM 'BEGIN{printf "%.1f", 85 + (r % 150)/10}')
    CURRENT=$(awk -v r=$RANDOM 'BEGIN{printf "%.1f", 18 + (r % 50)/10}')
    VIBRATION=$(awk -v r=$RANDOM 'BEGIN{printf "%.2f", 5.0 + (r % 300)/100}')
  else
    STATUS="RUNNING"
    ALARM="NONE"
    PRESSURE=$(awk -v r=$RANDOM 'BEGIN{printf "%.2f", 3.0 + (r % 150)/100}')   # 3.00 - 4.50 bar
    FLOW=$(awk -v r=$RANDOM 'BEGIN{printf "%.1f", 120 + (r % 400)/10}')       # 120.0 - 160.0 L/min
    TEMP=$(awk -v r=$RANDOM 'BEGIN{printf "%.1f", 45 + (r % 200)/10}')        # 45.0 - 65.0 °C
    CURRENT=$(awk -v r=$RANDOM 'BEGIN{printf "%.1f", 10 + (r % 40)/10}')      # 10.0 - 14.0 A
    VIBRATION=$(awk -v r=$RANDOM 'BEGIN{printf "%.2f", 0.8 + (r % 150)/100}') # 0.80 - 2.30 mm/s
  fi

  TS=$(date -Iseconds)

  PAYLOAD="{\"device_id\":\"PUMP-01\",\"status\":\"$STATUS\",\"pressure_bar\":$PRESSURE,\"flow_rate_lpm\":$FLOW,\"motor_temp_c\":$TEMP,\"current_amp\":$CURRENT,\"vibration_mms\":$VIBRATION,\"alarm\":\"$ALARM\",\"timestamp\":\"$TS\"}"

  echo "[$TS] Sending: $PAYLOAD"

  docker compose exec -T mqtt5 mosquitto_pub \
    -h localhost \
    -t "$TOPIC" \
    -m "$PAYLOAD" \
    -u "myuser" \
    -P "mypassword"

  sleep 1
done
