const mqtt = require("mqtt");

// รับค่าจาก Environment Variable (พร้อมค่า Default)
const PUMP_COUNT = parseInt(process.env.PUMP_COUNT, 10) || 10;
const INTERVAL_MS = parseInt(process.env.INTERVAL_MS, 10) || 1000;
const MQTT_URL = process.env.MQTT_URL || "mqtt://localhost:1883";
const MQTT_USER = process.env.MQTT_USER || "myuser";
const MQTT_PASS = process.env.MQTT_PASS || "mypassword";

const client = mqtt.connect(MQTT_URL, {
  username: MQTT_USER,
  password: MQTT_PASS,
  clientId: `scada_pump_sim_${Math.random().toString(16).slice(2, 8)}`,
});

const SCENARIOS = {
  RUNNING: {
    status: "RUNNING",
    alarm: "NONE",
    pressure: 3.8,
    flow: 140,
    temp: 52,
    current: 12.0,
    vib: 1.4,
  },
  STANDBY: {
    status: "STANDBY",
    alarm: "NONE",
    pressure: 0.0,
    flow: 0,
    temp: 32,
    current: 0.0,
    vib: 0.05,
  },
  OVER_TEMP: {
    status: "FAULT",
    alarm: "OVER_TEMP",
    pressure: 3.2,
    flow: 120,
    temp: 94,
    current: 16.5,
    vib: 2.8,
  },
  LOW_PRESSURE: {
    status: "WARNING",
    alarm: "LOW_PRESSURE",
    pressure: 0.9,
    flow: 35,
    temp: 58,
    current: 8.5,
    vib: 3.6,
  },
  HIGH_VIBRATION: {
    status: "WARNING",
    alarm: "HIGH_VIBRATION",
    pressure: 3.5,
    flow: 130,
    temp: 62,
    current: 13.5,
    vib: 6.2,
  },
  OVER_CURRENT: {
    status: "FAULT",
    alarm: "OVER_CURRENT",
    pressure: 1.5,
    flow: 50,
    temp: 78,
    current: 22.0,
    vib: 4.0,
  },
};

// สร้างรายชื่อปั๊มตามจำนวน PUMP_COUNT (เช่น PUMP-01 ถึง PUMP-10)
const pumps = Array.from({ length: PUMP_COUNT }, (_, i) => {
  const num = String(i + 1).padStart(2, "0");
  const id = `PUMP-${num}`;
  return {
    id,
    topic: `scada/plant1/${id.toLowerCase()}/telemetry`,
    scenario: "RUNNING",
    ticksLeft: Math.floor(Math.random() * 15) + 10,
    pressure: 3.5 + Math.random() * 0.6,
    flow: 130 + Math.random() * 20,
    temp: 48 + Math.random() * 6,
    current: 11.5 + Math.random() * 1.5,
    vib: 1.2 + Math.random() * 0.4,
  };
});

function smoothStep(current, target, rate, noiseRange) {
  const diff = target - current;
  const noise = (Math.random() - 0.5) * 2 * noiseRange;
  return Math.max(0, current + diff * rate + noise);
}

function pickNextScenario(currentScenario) {
  if (currentScenario !== "RUNNING") {
    return Math.random() < 0.8 ? "RUNNING" : currentScenario;
  }
  const r = Math.random();
  if (r < 0.65) return "RUNNING";
  if (r < 0.75) return "STANDBY";
  if (r < 0.81) return "OVER_TEMP";
  if (r < 0.87) return "LOW_PRESSURE";
  if (r < 0.94) return "HIGH_VIBRATION";
  return "OVER_CURRENT";
}
function generateData() {
  const timestamp = new Date().toISOString();

  pumps.forEach((p) => {
    p.ticksLeft--;
    if (p.ticksLeft <= 0) {
      p.scenario = pickNextScenario(p.scenario);
      p.ticksLeft = Math.floor(Math.random() * 15) + 10;
    }

    const target = SCENARIOS[p.scenario];
    p.pressure = smoothStep(p.pressure, target.pressure, 0.35, 0.08);
    p.flow = smoothStep(p.flow, target.flow, 0.35, 2.5);
    p.temp = smoothStep(p.temp, target.temp, 0.12, 0.4);
    p.current = smoothStep(p.current, target.current, 0.4, 0.25);
    p.vib = smoothStep(p.vib, target.vib, 0.25, 0.12);

    const payload = {
      device_id: p.id,
      status: target.status,
      alarm: target.alarm,
      pressure_bar: Number(p.pressure.toFixed(2)),
      flow_rate_lpm: Number(p.flow.toFixed(1)),
      motor_temp_c: Number(p.temp.toFixed(1)),
      current_amp: Number(p.current.toFixed(1)),
      vibration_mms: Number(p.vib.toFixed(2)),
      timestamp,
    };

    client.publish(p.topic, JSON.stringify(payload));
    console.log(`[${timestamp}] Published telemetry for ${PUMP_COUNT} pumps`);
    
  });
}
client.on("connect", () => {
  console.log(
    `Connected to ${MQTT_URL} | Simulating ${PUMP_COUNT} pumps every ${INTERVAL_MS}ms`,
  );

  setInterval(() => {
    generateData()
  }, INTERVAL_MS);
});

client.on("error", (err) => {
  console.error("MQTT Error:", err.message);
});
