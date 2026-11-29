#!/bin/bash

DEVICES=("PUMP-01" "PUMP-02" "PUMP-03")

while true; do
  TS=$(date -Iseconds)

  for DEV in "${DEVICES[@]}"; do
    # แปลงชื่อ device เป็นตัวพิมพ์เล็กสำหรับ Topic เช่น pump-01
    DEV_LOWER=$(echo "$DEV" | tr '[:upper:]' '[:lower:]')
    TOPIC="scada/plant1/${DEV_LOWER}/telemetry"

    # สุ่มเลข 0-99 เพื่อกำหนดเหตุการณ์
    EVENT=$((RANDOM % 100))

    if [ "$EVENT" -lt 70 ]; then
      # 1. ทำงานปกติ (70%)
      STATUS="RUNNING"
      ALARM="NONE"
      PRESSURE=$(awk -v r=$RANDOM 'BEGIN{printf "%.2f", 3.0 + (r % 150)/100}')
      FLOW=$(awk -v r=$RANDOM 'BEGIN{printf "%.1f", 120 + (r % 400)/10}')
      TEMP=$(awk -v r=$RANDOM 'BEGIN{printf "%.1f", 45 + (r % 200)/10}')
      CURRENT=$(awk -v r=$RANDOM 'BEGIN{printf "%.1f", 10 + (r % 40)/10}')
      VIBRATION=$(awk -v r=$RANDOM 'BEGIN{printf "%.2f", 0.8 + (r % 150)/100}')

    elif [ "$EVENT" -lt 80 ]; then
      # 2. สแตนด์บาย / หยุดทำงาน (10%)
      STATUS="STANDBY"
      ALARM="NONE"
      PRESSURE="0.00"
      FLOW="0.0"
      TEMP=$(awk -v r=$RANDOM 'BEGIN{printf "%.1f", 30 + (r % 80)/10}')
      CURRENT="0.0"
      VIBRATION="0.05"

    elif [ "$EVENT" -lt 85 ]; then
      # 3. มอเตอร์ร้อนจัด (5%)
      STATUS="FAULT"
      ALARM="OVER_TEMP"
      PRESSURE=$(awk -v r=$RANDOM 'BEGIN{printf "%.2f", 2.5 + (r % 100)/100}')
      FLOW=$(awk -v r=$RANDOM 'BEGIN{printf "%.1f", 100 + (r % 200)/10}')
      TEMP=$(awk -v r=$RANDOM 'BEGIN{printf "%.1f", 85 + (r % 150)/10}')
      CURRENT=$(awk -v r=$RANDOM 'BEGIN{printf "%.1f", 16 + (r % 40)/10}')
      VIBRATION=$(awk -v r=$RANDOM 'BEGIN{printf "%.2f", 2.5 + (r % 150)/100}')

    elif [ "$EVENT" -lt 90 ]; then
      # 4. แรงดันตก / น้ำแห้ง (5%)
      STATUS="WARNING"
      ALARM="LOW_PRESSURE"
      PRESSURE=$(awk -v r=$RANDOM 'BEGIN{printf "%.2f", 0.5 + (r % 100)/100}')
      FLOW=$(awk -v r=$RANDOM 'BEGIN{printf "%.1f", 10 + (r % 300)/10}')
      TEMP=$(awk -v r=$RANDOM 'BEGIN{printf "%.1f", 55 + (r % 150)/10}')
      CURRENT=$(awk -v r=$RANDOM 'BEGIN{printf "%.1f", 7 + (r % 30)/10}')
      VIBRATION=$(awk -v r=$RANDOM 'BEGIN{printf "%.2f", 3.5 + (r % 200)/100}')

    elif [ "$EVENT" -lt 95 ]; then
      # 5. สั่นสะเทือนสูง (5%)
      STATUS="WARNING"
      ALARM="HIGH_VIBRATION"
      PRESSURE=$(awk -v r=$RANDOM 'BEGIN{printf "%.2f", 2.8 + (r % 120)/100}')
      FLOW=$(awk -v r=$RANDOM 'BEGIN{printf "%.1f", 110 + (r % 300)/10}')
      TEMP=$(awk -v r=$RANDOM 'BEGIN{printf "%.1f", 60 + (r % 150)/10}')
      CURRENT=$(awk -v r=$RANDOM 'BEGIN{printf "%.1f", 12 + (r % 30)/10}')
      VIBRATION=$(awk -v r=$RANDOM 'BEGIN{printf "%.2f", 4.5 + (r % 350)/100}')

    else
      # 6. กระแสไฟเกิน / ใบพัดติดขัด (5%)
      STATUS="FAULT"
      ALARM="OVER_CURRENT"
      PRESSURE=$(awk -v r=$RANDOM 'BEGIN{printf "%.2f", 1.2 + (r % 100)/100}')
      FLOW=$(awk -v r=$RANDOM 'BEGIN{printf "%.1f", 30 + (r % 200)/10}')
      TEMP=$(awk -v r=$RANDOM 'BEGIN{printf "%.1f", 75 + (r % 150)/10}')
      CURRENT=$(awk -v r=$RANDOM 'BEGIN{printf "%.1f", 19 + (r % 60)/10}')
      VIBRATION=$(awk -v r=$RANDOM 'BEGIN{printf "%.2f", 3.0 + (r % 200)/100}')
    fi

    PAYLOAD="{\"device_id\":\"$DEV\",\"status\":\"$STATUS\",\"pressure_bar\":$PRESSURE,\"flow_rate_lpm\":$FLOW,\"motor_temp_c\":$TEMP,\"current_amp\":$CURRENT,\"vibration_mms\":$VIBRATION,\"alarm\":\"$ALARM\",\"timestamp\":\"$TS\"}"

    echo "[$TOPIC] $STATUS | $ALARM"

    docker compose exec -T mqtt5 mosquitto_pub \
      -h localhost \
      -t "$TOPIC" \
      -m "$PAYLOAD" \
      -u "myuser" \
      -P "mypassword"
  done

  sleep 1
done
