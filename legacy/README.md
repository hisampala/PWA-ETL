# ของเดิม (เก็บไว้อ้างอิง)

ไฟล์ในโฟลเดอร์นี้คือ generator รุ่นแรก เก็บไว้เทียบเท่านั้น ไม่ได้ถูกเรียกใช้แล้ว

- `simulator.js` — simulator รุ่นแรก ปั๊ม 10 ตัว สุ่ม scenario ตรง ๆ
- `send_pump_scada.sh`, `send_multi_pump_scada.sh` — ยิง MQTT ด้วย bash + mosquitto_pub

ตัวที่ใช้งานจริงอยู่ที่ `simulator/` ซึ่งจำลองระบบประปาทั้งระบบ
(2 เขตจ่ายน้ำ, 4 DMA, 12 เครื่องสูบ, 160 มาตร AMI, 8 จุดเก็บตัวอย่างน้ำ)
และรันเป็น service `simulator` ใน `compose.yaml`
