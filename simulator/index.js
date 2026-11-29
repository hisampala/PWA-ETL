"use strict";

const { createHash } = require("node:crypto");
const mqtt = require("mqtt");
const {
  SERVICE_AREAS,
  DMAS,
  STATIONS,
  DEVICES,
  SAMPLE_POINTS,
  CUSTOMER_METERS,
  AMI_METERS_PER_DMA,
} = require("./lib/assets");
const { Pump } = require("./lib/pump");
const { Dma } = require("./lib/dma");
const { MeterFleet } = require("./lib/meters");
const { QualitySensors } = require("./lib/quality");
const { Chaos } = require("./lib/chaos");
const { WorkOrderBook } = require("./lib/workorder");

const CFG = {
  mqttUrl: process.env.MQTT_URL || "mqtt://localhost:1883",
  mqttUser: process.env.MQTT_USER || "myuser",
  mqttPass: process.env.MQTT_PASS || "mypassword",
  intervalMs: int(process.env.INTERVAL_MS, 2000),
  reservoirIntervalMs: int(process.env.RESERVOIR_INTERVAL_MS, 10000),
  qualityIntervalMs: int(process.env.QUALITY_INTERVAL_MS, 60000),
  // รอบการอ่านมาตรวัดน้ำผู้ใช้ ของจริงคือรายชั่วโมง ย่อลงเพื่อให้เห็นข้อมูลเร็วตอน demo
  amiIntervalMs: int(process.env.AMI_INTERVAL_MS, 120000),
  billingIntervalMs: int(process.env.BILLING_INTERVAL_MS, 120000),
  assetRepublishMs: int(process.env.ASSET_REPUBLISH_MS, 60000),
  wearAccel: num(process.env.WEAR_ACCEL, 1500),
  leakAccel: num(process.env.LEAK_ACCEL, 1500),
  chaosScale: num(process.env.CHAOS, 1),
  dropoutRate: num(process.env.DROPOUT_RATE, 0.0006),
  sensorFaultRate: num(process.env.SENSOR_FAULT_RATE, 0.0004),
  qos: int(process.env.MQTT_QOS, 1),
};

// ---------------------------------------------------------------- ประกอบระบบ

const stationByCode = new Map(STATIONS.map((s) => [s.station_code, s]));

const pumps = DEVICES.map((spec) => new Pump(spec, { wearAccel: CFG.wearAccel }));
const pumpsByStation = new Map();
for (const pump of pumps) {
  const code = pump.spec.station_code;
  if (!pumpsByStation.has(code)) pumpsByStation.set(code, []);
  pumpsByStation.get(code).push(pump);
}

const dmas = DMAS.map((spec) => {
  const station = STATIONS.find((s) => s.dma_code === spec.dma_code);
  return new Dma(spec, station, { leakAccel: CFG.leakAccel });
});
const dmaByCode = new Map(dmas.map((d) => [d.code, d]));

const meterFleet = new MeterFleet(CUSTOMER_METERS);
const qualitySensors = new QualitySensors(SAMPLE_POINTS);
const chaos = new Chaos({ enabled: CFG.chaosScale > 0, scale: CFG.chaosScale });
const workOrders = new WorkOrderBook();

// หน้าที่ของเครื่องสูบในสถานี: ตัวนำหนึ่งตัว ตัวช่วยหนึ่งตัว ที่เหลือสำรอง
// สลับหน้าที่เป็นระยะ เพื่อให้ชั่วโมงเดินเครื่องกระจายทั่วสถานี เหมือนแผน duty-standby ของจริง
const DUTY_ORDER = ["LEAD", "ASSIST", "STANDBY"];
let dutyOffset = 0;
function assignDuty() {
  for (const [, group] of pumpsByStation) {
    group.forEach((pump, i) => {
      pump.dutyRole = DUTY_ORDER[(i + dutyOffset) % DUTY_ORDER.length];
    });
  }
}
assignDuty();

// ตั้งให้เครื่องหนึ่งตัวมีนาฬิกาคลาดไป 7 วินาที เพื่อบังคับให้ pipeline ต้องรับมือ
pumps[2].clockSkewMs = 7000;

const counters = {
  pump: 0, dma: 0, reservoir: 0, quality: 0, ami: 0,
  billing: 0, events: 0, workOrders: 0, dropped: 0, delayed: 0,
};
let lastTickMs = Date.now();
let lastAmiMs = Date.now();

const client = mqtt.connect(CFG.mqttUrl, {
  username: CFG.mqttUser,
  password: CFG.mqttPass,
  clientId: `water-sim-${Math.random().toString(16).slice(2, 10)}`,
  reconnectPeriod: 2000,
  clean: true,
});

// ------------------------------------------------------------------ topic

function publish(topic, payload, retain = false) {
  client.publish(topic, JSON.stringify(payload), { qos: CFG.qos, retain });
}

function publishWithChaos(topic, payload, kind) {
  for (const msg of chaos.process(payload, kind)) {
    if (msg.delayMs > 0) {
      counters.delayed += 1;
      setTimeout(() => publish(topic, msg.payload), msg.delayMs);
    } else {
      publish(topic, msg.payload);
    }
  }
}

function pumpTopic(spec) {
  return `scada/${spec.area_code}/${spec.dma_code}/${spec.station_code}/${spec.device_code}/telemetry`;
}
function eventTopic(areaCode, dmaCode, assetCode) {
  return `scada/${areaCode}/${dmaCode}/${assetCode}/event`;
}
function dmaFlowTopic(spec) {
  return `scada/${spec.area_code}/${spec.dma_code}/inlet/flow`;
}
function reservoirTopic(station) {
  return `scada/${station.area_code}/${station.dma_code}/${station.reservoir_code}/level`;
}
function qualityTopic(point) {
  return `wq/${point.area_id ?? point.area_code}/${point.dma_id ?? point.dma_code}/${point.point_id ?? point.point_code}/sample`;
}

let lastAssetMasterHash = null;

/**
 * ส่ง asset master แบบ retain และ **ส่งเฉพาะเมื่อเนื้อหาเปลี่ยน**
 *
 * master data ไม่ควรส่งซ้ำทุกนาที payload ของ 100 DMA มี 4,000 มาตรและ 300 เครื่องสูบ
 * ขนาดราว 1.3MB ถ้าส่งทุก 60 วินาทีจะเขียนลงชั้น raw ประมาณ 78MB ต่อชั่วโมงโดยไม่ได้อะไรเพิ่ม
 *
 * retain ทำให้ผู้รับที่ subscribe ทีหลัง (เช่น Node-RED ที่เพิ่ง restart)
 * ได้ข้อมูลล่าสุดทันทีอยู่แล้ว จึงไม่ต้องส่งซ้ำเพื่อกันพลาด
 *
 * duty_role และ runtime_hours ไม่อยู่ใน payload นี้ เพราะเป็นสถานะการเดินเครื่อง
 * ไม่ใช่ข้อมูลหลัก และมาทาง telemetry อยู่แล้ว ถ้าใส่ไว้จะทำให้ hash เปลี่ยนทุกรอบ
 */
function publishAssetMaster() {
  const body = {
    schema_version: 3,
    service_areas: SERVICE_AREAS,
    dmas: DMAS.map((d) => {
      const { sim, ...rest } = d;
      return { ...rest, ami_meter_count: AMI_METERS_PER_DMA };
    }),
    stations: STATIONS.map((s) => {
      const { sim, ...rest } = s;
      return rest;
    }),
    sample_points: SAMPLE_POINTS,
    customer_meters: CUSTOMER_METERS,
    devices: pumps.map((p) => ({ ...p.spec })),
  };

  const serialized = JSON.stringify(body);
  const hash = createHash("sha256").update(serialized).digest("hex");
  if (hash === lastAssetMasterHash) return;
  lastAssetMasterHash = hash;

  publish("asset/master", { ...body, ts: new Date().toISOString() }, true);
  console.log(
    `[sim] ส่ง asset master (${(serialized.length / 1024).toFixed(0)} KB) ` +
      `${DMAS.length} DMA, ${pumps.length} เครื่องสูบ, ${CUSTOMER_METERS.length} มาตร`,
  );
}

// ------------------------------------------------------------------- รอบงาน

/**
 * ตัวควบคุมสถานีสูบจ่าย: ตัดสินว่าจะเดินเครื่องกี่ตัว และให้เดินที่รอบเท่าไร
 *
 * วิธีนี้คือการจัดลำดับเดินเครื่อง (pump staging) ที่สถานีจริงใช้
 * เปิดเครื่องตามลำดับหน้าที่ LEAD, ASSIST, STANDBY จนกำลังสูบรวมพอกับน้ำที่ต้องจ่าย
 * แล้วให้ทุกเครื่องที่เดินอยู่แบ่งภาระเท่า ๆ กันด้วยรอบเดียวกัน
 *
 * เกณฑ์เปิดและปิดต่างกัน (1.02 กับ 1.15) เป็น hysteresis กันเครื่องเปิดปิดถี่
 * ซึ่งในงานจริงทำให้มอเตอร์และสตาร์ตเตอร์เสียเร็ว
 *
 * @returns {{wantRun: Map<string, boolean>, speedCommand: number}}
 */
function stageStation(group, commandM3h) {
  const ordered = [...group].sort(
    (a, b) => DUTY_ORDER.indexOf(a.dutyRole) - DUTY_ORDER.indexOf(b.dutyRole),
  );

  const wantRun = new Map();
  let stagedCapacity = 0;
  for (const pump of ordered) {
    const isOn = pump.state === "RUNNING" || pump.state === "STARTING";
    const threshold = commandM3h * (isOn ? 1.15 : 1.02);
    const run = pump.availableCapacityM3h > 0 && commandM3h > 1 && stagedCapacity < threshold;
    wantRun.set(pump.code, run);
    if (run) stagedCapacity += pump.availableCapacityM3h;
  }

  // รอบที่สั่ง = น้ำที่ต้องจ่าย หารด้วยกำลังสูบของเครื่องที่กำลังเดินอยู่
  const speedCommand = stagedCapacity > 0 ? commandM3h / stagedCapacity : 1;
  return { wantRun, speedCommand };
}

/**
 * หนึ่ง tick ของการจำลอง
 *
 * ลำดับสำคัญ: DMA คำนวณความต้องการใช้น้ำและน้ำรั่วก่อน แล้วออกคำสั่งเดินเครื่องสูบ
 * เครื่องสูบตอบสนอง แล้ว DMA จึงปิดสมดุลมวลน้ำด้วย flow ที่ได้จริง
 * ลำดับนี้ทำให้แรงดันใน DMA เป็นผลลัพธ์ของการควบคุมจริง ไม่ใช่ค่าที่สุ่มขึ้นมา
 */
function tick() {
  const nowMs = Date.now();
  const dtSeconds = Math.max(0.2, (nowMs - lastTickMs) / 1000);
  lastTickMs = nowMs;

  for (const dma of dmas) {
    const station = STATIONS.find((s) => s.dma_code === dma.code);
    const group = pumpsByStation.get(station.station_code) ?? [];

    const { commandM3h, suctionBar } = dma.beginTick(nowMs, dtSeconds);
    const { wantRun, speedCommand } = stageStation(group, commandM3h);

    let pumpTotalFlow = 0;
    for (const pump of group) {
      // gateway หลุด: อุปกรณ์หยุดส่งข้อมูลไปชั่วขณะ แต่ตัวเครื่องยังเดินอยู่
      if (!pump.isOffline(nowMs) && Math.random() < CFG.dropoutRate) {
        pump.goOffline(nowMs, (15 + Math.random() * 75) * 1000);
      }
      pump.maybeInjectSensorFault(nowMs, CFG.sensorFaultRate);

      const { telemetry, events } = pump.tick(nowMs, dtSeconds, {
        wantRun: wantRun.get(pump.code) ?? false,
        speedCommand,
        suctionBar,
      });
      if (pump.state === "RUNNING" || pump.state === "STARTING") pumpTotalFlow += pump.flowM3h;

      for (const ev of events) {
        publish(eventTopic(ev.area_id, ev.dma_id, ev.device_id), ev);
        counters.events += 1;
      }

      if (pump.isOffline(nowMs)) {
        counters.dropped += 1;
        continue;
      }
      publishWithChaos(pumpTopic(pump.spec), telemetry, "pump");
      counters.pump += 1;
    }

    const { flow, reservoir, events } = dma.endTick(nowMs, dtSeconds, pumpTotalFlow);
    dma.lastReservoirMsg = reservoir;

    for (const ev of events) {
      publish(eventTopic(ev.area_id, ev.dma_id, ev.device_id), ev);
      counters.events += 1;
    }

    publishWithChaos(dmaFlowTopic(dma.spec), flow, "dma");
    counters.dma += 1;
  }

  for (const wo of workOrders.tick(nowMs, pumps, dmas)) {
    publish("cmms/workorder", wo);
    counters.workOrders += 1;
  }
}

function emitReservoirs() {
  for (const dma of dmas) {
    if (!dma.lastReservoirMsg) continue;
    const station = STATIONS.find((s) => s.dma_code === dma.code);
    publishWithChaos(reservoirTopic(station), dma.lastReservoirMsg, "reservoir");
    counters.reservoir += 1;
  }
}

function emitQuality() {
  const nowMs = Date.now();
  for (const dma of dmas) {
    const { samples, events } = qualitySensors.sample(nowMs, CFG.qualityIntervalMs / 1000, dma);
    for (const ev of events) {
      publish(eventTopic(ev.area_id, ev.dma_id, ev.device_id), ev);
      counters.events += 1;
    }
    for (const sample of samples) {
      publishWithChaos(qualityTopic(sample), sample, "quality");
      counters.quality += 1;
    }
  }
}

function emitAmiReadings() {
  const nowMs = Date.now();
  const intervalSeconds = (nowMs - lastAmiMs) / 1000;
  lastAmiMs = nowMs;
  for (const dma of dmas) {
    for (const reading of meterFleet.read(nowMs, dma, intervalSeconds)) {
      publish(`ami/${reading.area_id}/${reading.dma_id}/${reading.meter_id}/reading`, reading);
      counters.ami += 1;
    }
  }
}

function emitBilling() {
  const nowMs = Date.now();
  for (const dma of dmas) {
    publish(`billing/${dma.spec.area_code}/${dma.code}/consumption`, dma.drainBillingHour(nowMs));
    counters.billing += 1;
  }
}

function logStatus() {
  const worstPumps = [...pumps].sort((a, b) => a.healthIndex - b.healthIndex).slice(0, 2);
  const faults = pumps.filter((p) => p.state === "FAULT" || p.state === "MAINTENANCE");
  const dmaStatus = dmas
    .map((d) => {
      const nrw = d.leakM3h / Math.max(0.1, d.demandM3h + d.leakM3h);
      return `${d.code.replace("DMA-", "")} P=${d.zonePressureBar.toFixed(2)} Q=${d.inletFlowM3h.toFixed(0)} leak=${(nrw * 100).toFixed(0)}% res=${d.reservoirPctFull.toFixed(0)}%${d.burst ? " BURST" : ""}`;
    })
    .join(" | ");

  console.log(
    `[sim] pump=${counters.pump} dma=${counters.dma} wq=${counters.quality} ami=${counters.ami} ` +
      `ev=${counters.events} wo=${counters.workOrders} drop=${counters.dropped} late=${counters.delayed}`,
  );
  console.log(`[sim] ${dmaStatus}`);
  if (faults.length) {
    console.log(`[sim] เครื่องที่ไม่พร้อมใช้: ${faults.map((p) => `${p.code}:${p.state}`).join(", ")}`);
  }
  console.log(
    `[sim] สุขภาพต่ำสุด: ${worstPumps.map((p) => `${p.code}:${p.healthIndex.toFixed(0)}`).join(", ")}`,
  );
}

client.on("connect", () => {
  console.log(
    `[sim] เชื่อมต่อ ${CFG.mqttUrl} | ${SERVICE_AREAS.length} เขตจ่ายน้ำ, ${dmas.length} DMA, ` +
      `${pumps.length} เครื่องสูบ, ${SAMPLE_POINTS.length} จุดเก็บตัวอย่าง, ${CUSTOMER_METERS.length} มาตร AMI`,
  );
  console.log(
    `[sim] interval=${CFG.intervalMs}ms wearAccel=${CFG.wearAccel}x leakAccel=${CFG.leakAccel}x chaos=${CFG.chaosScale}`,
  );

  publishAssetMaster();
  // อ่านมาตรรอบแรกทันที เพื่อให้ข้อมูลฝั่งผู้ใช้น้ำมีค่าตั้งต้นเร็วขึ้น
  setTimeout(emitAmiReadings, 3000);

  setInterval(tick, CFG.intervalMs);
  setInterval(emitReservoirs, CFG.reservoirIntervalMs);
  setInterval(emitQuality, CFG.qualityIntervalMs);
  setInterval(emitAmiReadings, CFG.amiIntervalMs);
  setInterval(emitBilling, CFG.billingIntervalMs);
  setInterval(publishAssetMaster, CFG.assetRepublishMs);
  setInterval(logStatus, 30000);
  setInterval(() => {
    dutyOffset += 1;
    assignDuty();
    console.log(`[sim] สลับหน้าที่เครื่องสูบ offset=${dutyOffset}`);
  }, 600000);
});

client.on("error", (err) => console.error("[sim] mqtt error:", err.message));
client.on("reconnect", () => console.log("[sim] กำลังเชื่อมต่อใหม่..."));

process.on("SIGTERM", shutdown);
process.on("SIGINT", shutdown);
function shutdown() {
  console.log("[sim] กำลังปิด สถิติข้อมูลสกปรก:", JSON.stringify(chaos.summary()));
  client.end(true, () => process.exit(0));
}

function int(v, d) {
  const n = parseInt(v, 10);
  return Number.isFinite(n) ? n : d;
}
function num(v, d) {
  const n = parseFloat(v);
  return Number.isFinite(n) ? n : d;
}
