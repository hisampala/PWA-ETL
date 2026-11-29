"use strict";

const { randomUUID } = require("node:crypto");

const AMBIENT_BASE_C = 29;
const SUPPLY_VOLTAGE = 400;
const POWER_FACTOR = 0.86;
const MOTOR_EFFICIENCY = 0.92;
const NOMINAL_RPM = 2900;
const BEARING_LIFE_HOURS = 30000;
const IMPELLER_LIFE_HOURS = 55000;
const SEAL_LIFE_HOURS = 20000;
const THERMAL_TAU_S = 180;

/**
 * เครื่องสูบจ่ายน้ำหนึ่งเครื่องในสถานีสูบจ่าย
 *
 * ประกอบด้วย ไฮดรอลิกตามกฎ affinity law, โมเดลความร้อนอันดับหนึ่ง,
 * การสึกหรอ 3 ส่วนที่แยกกัน และวงจรชีวิตเสีย-ซ่อม
 *
 * เครื่องสูบดูดน้ำจากถังเก็บน้ำใสของสถานี แล้วอัดเข้าเส้นท่อจ่ายน้ำของ DMA
 * คำสั่งเดินเครื่องมาจากตัวควบคุมแรงดันของ DMA ไม่ใช่สุ่มเอง
 * (ดู `lib/dma.js` ซึ่งเป็นตัวสั่ง demandSignal และส่งแรงดันด้านดูดมาให้)
 *
 * การสึกหรอถูกเร่งด้วย `wearAccel` เพื่อให้เห็นเส้นเสื่อมสภาพที่ปกติใช้เวลาหลายปี
 * ภายในการ demo ไม่กี่นาที ถ้าต้องการเวลาจริงให้ตั้ง WEAR_ACCEL=1
 */
class Pump {
  constructor(spec, opts = {}) {
    this.spec = spec;
    this.wearAccel = opts.wearAccel ?? 1500;
    this.rng = opts.rng ?? Math.random;

    this.state = "STANDBY";
    this.dutyRole = "LAG";
    this.runtimeHours = hoursSince(spec.install_date) * 0.3; // สมมติ duty ประมาณ 30% ตั้งแต่ติดตั้ง
    this.startCount = Math.floor(this.runtimeHours / 90);

    // การสึกหรอ 3 ส่วนแยกกัน ค่าเริ่มต้นคำนวณจากอายุเครื่อง ทำให้เครื่องสูบแต่ละตัวต่างกัน
    const age = hoursSince(spec.install_date);
    this.wear = {
      bearing: clamp01((age * 0.3 * spec.wear_rate) / BEARING_LIFE_HOURS),
      impeller: clamp01((age * 0.3 * spec.wear_rate) / IMPELLER_LIFE_HOURS),
      seal: clamp01((age * 0.3 * spec.wear_rate) / SEAL_LIFE_HOURS),
    };

    this.motorTempC = AMBIENT_BASE_C;
    this.vibrationMms = 0.08;
    this.suctionBar = 0.4;
    this.dischargeBar = 0;
    this.headBar = 0;
    this.flowM3h = 0;
    this.rpm = 0;
    this.speedRatio = 0;
    this.speedTarget = 0;
    this.powerKw = 0;
    this.hydraulicKw = 0;
    this.currentAmp = 0;
    this.voltageV = SUPPLY_VOLTAGE;
    this.pumpEfficiency = 0;
    this.totalEnergyKwh = 0;
    this.totalVolumeM3 = 0;

    this.activeAlarm = "NONE";
    this.faultUntil = 0;
    this.maintenanceUntil = 0;
    this.cavitating = false;
    this.sensorFault = null; // รูปแบบ { field, frozenValue, until }
    this.offlineUntil = 0;
    this.clockSkewMs = 0;
    this.seq = 0;
  }

  get code() {
    return this.spec.device_code;
  }

  /** true เมื่อเครื่องสูบไม่ควรส่งข้อมูลเลย (gateway หลุด) */
  isOffline(nowMs) {
    return nowMs < this.offlineUntil;
  }

  /** กำลังสูบสูงสุดที่เครื่องนี้ให้ได้ตอนนี้ ใช้ให้ตัวควบคุม DMA วางแผนจำนวนเครื่องที่ต้องเดิน */
  get availableCapacityM3h() {
    if (this.state === "FAULT" || this.state === "MAINTENANCE") return 0;
    return this.spec.rated_flow_m3h * (1 - 0.28 * this.wear.impeller);
  }

  /**
   * เดินโมเดลไปข้างหน้าหนึ่งก้าว
   *
   * @param {number} nowMs     เวลานาฬิกาจริงเป็น ms
   * @param {number} dtSeconds ขนาดก้าวเวลา
   * @param {object} command   คำสั่งจากตัวควบคุมสถานี
   * @param {boolean} command.wantRun      สถานีสั่งให้เครื่องนี้เดินหรือไม่ (ตามแผน duty-standby)
   * @param {number}  command.speedCommand รอบที่ต้องการ 0..1 คำนวณจากน้ำที่ต้องจ่ายหารด้วยกำลังที่เดินอยู่
   * @param {number}  command.suctionBar   แรงดันด้านดูดจากถังเก็บน้ำใส
   * @returns {{telemetry: object, events: object[]}}
   */
  tick(nowMs, dtSeconds, command) {
    const events = [];
    const spec = this.spec;
    const { wantRun = false, speedCommand = 1, suctionBar = 0.4 } = command ?? {};

    this.suctionBar = Math.max(0, suctionBar);

    this.#advanceLifecycle(nowMs, wantRun, events);
    this.#advanceSpeed(dtSeconds, speedCommand);
    this.#advanceHydraulics();
    this.#advanceThermal(dtSeconds);
    this.#advanceVibration(dtSeconds);
    this.#advanceWear(dtSeconds);

    const alarm = this.#evaluateAlarm(nowMs, events);

    const energyKwh = (this.powerKw * dtSeconds) / 3600;
    const volumeM3 = (this.flowM3h * dtSeconds) / 3600;
    this.totalEnergyKwh += energyKwh;
    this.totalVolumeM3 += volumeM3;
    if (this.state === "RUNNING") this.runtimeHours += dtSeconds / 3600;

    this.seq += 1;
    const telemetry = {
      schema_version: 3,
      msg_id: randomUUID(),
      seq: this.seq,
      device_id: spec.device_code,
      station_id: spec.station_code,
      dma_id: spec.dma_code,
      area_id: spec.area_code,
      ts: new Date(nowMs + this.clockSkewMs).toISOString(),
      status: this.state,
      alarm,
      suction_bar: r2(this.suctionBar),
      discharge_bar: r2(this.dischargeBar),
      flow_m3h: r1(this.flowM3h),
      motor_temp_c: r1(this.motorTempC),
      current_amp: r1(this.currentAmp),
      voltage_v: r1(this.voltageV),
      power_kw: r2(this.powerKw),
      vibration_mms: r2(this.vibrationMms),
      rpm: Math.round(this.rpm),
      runtime_hours: r1(this.runtimeHours),
      // อุปกรณ์หน้างานส่งค่า health แบบหยาบของตัวเองมาด้วย
      // แต่ warehouse จะคำนวณค่าที่เชื่อถือได้ใหม่จากค่าวัดจริง
      edge_health_index: r1(this.healthIndex),
    };

    this.#applySensorFault(nowMs, telemetry);
    return { telemetry, events };
  }

  // ------------------------------------------------------------ วงจรชีวิต

  #advanceLifecycle(nowMs, wantRun, events) {
    const prev = this.state;

    if (this.state === "MAINTENANCE") {
      if (nowMs >= this.maintenanceUntil) {
        this.#completeRepair(nowMs, events);
        this.state = "STARTING";
      }
    } else if (this.state === "FAULT") {
      if (nowMs >= this.faultUntil) {
        this.state = "MAINTENANCE";
        this.maintenanceUntil = nowMs + this.#repairDurationMs();
        events.push(this.#event(nowMs, "MAINT_START", { alarm_code: this.activeAlarm }));
      }
    } else if (this.state === "STARTING") {
      // ถือว่าเดินเครื่องแล้วเมื่อรอบขึ้นถึงเกือบเท่าเป้าหมายของ VFD
      // (เทียบกับเป้าหมาย ไม่ใช่ค่าคงที่ เพราะ VFD ลดรอบตามความต้องการใช้น้ำ)
      if (this.speedTarget > 0 && this.speedRatio >= this.speedTarget * 0.97) {
        this.state = "RUNNING";
      }
    } else if (this.state === "STOPPING") {
      if (this.speedRatio < 0.05) this.state = "STANDBY";
    } else {
      if (wantRun && this.state === "STANDBY") {
        this.state = "STARTING";
        this.startCount += 1;
      } else if (!wantRun && this.state === "RUNNING") {
        this.state = "STOPPING";
      }
    }

    if (prev !== this.state) {
      events.push(this.#event(nowMs, "STATE_CHANGE", { from_status: prev, to_status: this.state }));
    }
  }

  #repairDurationMs() {
    const base = { A: 90, B: 60, C: 35 }[this.spec.criticality] ?? 60;
    return (base + this.rng() * base) * 1000; // คิดเป็นวินาทีของเวลาจริง ย่อให้เหมาะกับการ demo
  }

  #completeRepair(nowMs, events) {
    const fixed = [];
    if (this.wear.bearing > 0.5) { this.wear.bearing = 0.05; fixed.push("แบริ่ง"); }
    if (this.wear.impeller > 0.6) { this.wear.impeller = 0.1; fixed.push("ใบพัด"); }
    if (this.wear.seal > 0.6) { this.wear.seal = 0.05; fixed.push("ซีล"); }
    if (fixed.length === 0) { this.wear.bearing *= 0.7; fixed.push("ตรวจสภาพทั่วไป"); }

    this.spec.overhaul_date = new Date(nowMs).toISOString().slice(0, 10);
    this.motorTempC = AMBIENT_BASE_C + 4;
    this.activeAlarm = "NONE";
    events.push(this.#event(nowMs, "MAINT_END", { parts_replaced: fixed }));
  }

  // ------------------------------------------------------- กลศาสตร์และไฟฟ้า

  #advanceSpeed(dt, speedCommand) {
    let target = 0;
    if (this.state === "RUNNING" || this.state === "STARTING") {
      // VFD เดินตามรอบที่ตัวควบคุมสั่ง แต่ไม่ต่ำกว่าจุดที่เดินเครื่องได้นิ่ง
      target = clamp(speedCommand, 0.55, 1.0);
    }
    if (this.state === "STOPPING" || this.state === "STANDBY" || this.state === "MAINTENANCE") target = 0;
    if (this.state === "FAULT") target = 0.12; // ทริปแล้วแต่ยังมีไฟเลี้ยง ใบพัดยังหมุนตามแรงเฉื่อย

    this.speedTarget = target;
    const rate = target > this.speedRatio ? 0.6 : 0.8; // เร่งขึ้นช้ากว่าลดลง
    this.speedRatio = approach(this.speedRatio, target, rate * dt);
    this.rpm = this.speedRatio * NOMINAL_RPM * (1 + noise(this.rng, 0.004));
  }

  #advanceHydraulics() {
    const spec = this.spec;
    const n = this.speedRatio;
    const impellerLoss = this.wear.impeller;

    // กฎ affinity law: Q แปรผันตาม N และ H แปรผันตาม N กำลังสอง การสึกหรอกินทั้งสองค่า
    let flow = spec.rated_flow_m3h * n * (1 - 0.28 * impellerLoss);
    let head = spec.rated_head_bar * n * n * (1 - 0.22 * impellerLoss);

    // คาวิเทชันเกิดเมื่อแรงดันด้านดูดเหลือน้อยที่รอบสูง และแย่ลงเมื่อใบพัดสึก
    const suctionMargin = this.suctionBar - spec.suction_min_bar;
    const cavRisk =
      suctionMargin < 0.1 ? 0.06 : n > 0.92 ? 0.004 + impellerLoss * 0.02 : 0.0005;
    if (this.cavitating) {
      if (this.rng() < 0.08) this.cavitating = false;
    } else if (this.rng() < cavRisk) {
      this.cavitating = true;
    }
    if (this.cavitating) {
      flow *= 0.72;
      head *= 0.6;
    }

    // ซีลที่สึกทำให้แรงดันด้านจ่ายรั่วหายไป
    head *= 1 - 0.12 * Math.max(0, this.wear.seal - 0.5);

    this.flowM3h = Math.max(0, flow * (1 + noise(this.rng, 0.012)));
    this.headBar = Math.max(0, head * (1 + noise(this.rng, 0.015)));
    this.dischargeBar = this.speedRatio < 0.02 ? this.suctionBar : this.suctionBar + this.headBar;

    // คำนวณกำลังไฮดรอลิกก่อน แล้วไปเป็นกำลังที่เพลาและกำลังไฟฟ้า
    const flowM3s = this.flowM3h / 3600;
    this.hydraulicKw = (this.headBar * 1e5 * flowM3s) / 1000;

    const bep = 0.85; // จุดประสิทธิภาพสูงสุด (BEP) ในหน่วยรอบที่ normalise แล้ว
    const offBep = Math.abs(n - bep);
    this.pumpEfficiency = clamp(
      0.79 * (1 - 0.35 * impellerLoss) * (1 - 1.1 * offBep * offBep) - (this.cavitating ? 0.08 : 0),
      0.12,
      0.85,
    );

    const shaftKw = this.hydraulicKw / this.pumpEfficiency;
    const friction = 0.35 * this.wear.bearing * this.spec.rated_power_kw * 0.05;
    this.powerKw = this.speedRatio < 0.02 ? 0 : (shaftKw + friction) / MOTOR_EFFICIENCY;

    this.voltageV = SUPPLY_VOLTAGE * (1 + noise(this.rng, 0.012));
    this.currentAmp =
      this.powerKw <= 0 ? 0 : (this.powerKw * 1000) / (Math.sqrt(3) * this.voltageV * POWER_FACTOR);
  }

  #advanceThermal(dt) {
    const hour = new Date().getHours();
    const ambient = AMBIENT_BASE_C + 4 * Math.sin(((hour - 9) / 24) * 2 * Math.PI);
    const load = this.spec.rated_power_kw > 0 ? this.powerKw / this.spec.rated_power_kw : 0;

    // อุณหภูมิที่สภาวะคงตัวเพิ่มตามกำลังสองของโหลด และตามแรงเสียดทานของแบริ่ง
    let steady = ambient + 48 * load * load + 22 * this.wear.bearing;
    if (this.activeAlarm === "OVER_TEMP") steady += 18; // กรณีระบบระบายความร้อนเสียจริง
    if (this.state === "STANDBY" || this.state === "MAINTENANCE") steady = ambient + 2;

    const alpha = 1 - Math.exp(-dt / THERMAL_TAU_S);
    this.motorTempC += (steady - this.motorTempC) * alpha + noise(this.rng, 0.004) * 10;
  }

  #advanceVibration(dt) {
    const n = this.speedRatio;
    let target =
      0.05 + n * (0.9 + 6.5 * Math.pow(this.wear.bearing, 1.8)) + n * 1.6 * this.wear.impeller;
    if (this.cavitating) target += 2.4;
    if (this.state === "STARTING") target += 1.2;

    this.vibrationMms = Math.max(
      0.02,
      approach(this.vibrationMms, target, 0.5 * dt) * (1 + noise(this.rng, 0.05)),
    );
  }

  #advanceWear(dt) {
    if (this.state !== "RUNNING" && this.state !== "STARTING") return;
    const hours = (dt / 3600) * this.wearAccel * this.spec.wear_rate;

    // ความร้อนและการสั่นเร่งกลไกความเสียหายของตัวมันเอง
    const thermalStress = 1 + Math.max(0, (this.motorTempC - 70) / 25) * 1.6;
    const vibStress = 1 + Math.max(0, (this.vibrationMms - 3.5) / 4) * 1.4;

    this.wear.bearing = clamp01(this.wear.bearing + (hours / BEARING_LIFE_HOURS) * vibStress * thermalStress);
    this.wear.impeller = clamp01(this.wear.impeller + (hours / IMPELLER_LIFE_HOURS) * (this.cavitating ? 3.5 : 1));
    this.wear.seal = clamp01(this.wear.seal + (hours / SEAL_LIFE_HOURS) * thermalStress);
  }

  // ----------------------------------------------------------------- alarm

  #evaluateAlarm(nowMs, events) {
    const spec = this.spec;
    const prev = this.activeAlarm;
    let next = "NONE";

    if (this.state === "MAINTENANCE") {
      next = "MAINTENANCE";
    } else if (this.state === "FAULT") {
      next = prev === "NONE" ? "OVER_TEMP" : prev; // ล็อก alarm ตัวที่ทำให้ทริปไว้
    } else if (this.state === "RUNNING") {
      if (this.motorTempC >= spec.temp_alarm_c) next = "OVER_TEMP";
      else if (this.currentAmp >= spec.current_warn_a * 1.25) next = "OVER_CURRENT";
      else if (this.suctionBar < spec.suction_min_bar) next = "LOW_SUCTION";
      else if (this.flowM3h < spec.rated_flow_m3h * 0.08) next = "DRY_RUN";
      else if (this.vibrationMms >= spec.vib_alarm_mms) next = "HIGH_VIBRATION";
      else if (this.cavitating) next = "CAVITATION";
      else if (this.wear.bearing > 0.82) next = "BEARING_WEAR";
      else if (this.wear.seal > 0.85) next = "SEAL_LEAK";
      else if (this.sensorFault) next = "SENSOR_FAULT";
    }

    // alarm ระดับวิกฤตทำให้เครื่องทริป
    if (
      this.state === "RUNNING" &&
      (next === "OVER_TEMP" || next === "OVER_CURRENT" || next === "DRY_RUN" || next === "LOW_SUCTION")
    ) {
      this.state = "FAULT";
      this.faultUntil = nowMs + (8 + this.rng() * 20) * 1000;
    }

    if (next !== prev) {
      if (prev !== "NONE") {
        events.push(this.#event(nowMs, "ALARM_CLEARED", { alarm_code: prev }));
      }
      if (next !== "NONE") {
        events.push(
          this.#event(nowMs, "ALARM_RAISED", {
            alarm_code: next,
            detail: {
              motor_temp_c: r1(this.motorTempC),
              vibration_mms: r2(this.vibrationMms),
              current_amp: r1(this.currentAmp),
              suction_bar: r2(this.suctionBar),
              discharge_bar: r2(this.dischargeBar),
              bearing_wear: r2(this.wear.bearing),
            },
          }),
        );
      }
      this.activeAlarm = next;
    }
    return next;
  }

  /** เซ็นเซอร์ค้าง (stuck-at): ค่าที่อ่านได้หยุดนิ่งทั้งที่กระบวนการยังเดินต่อ */
  maybeInjectSensorFault(nowMs, probability) {
    if (this.sensorFault) {
      if (nowMs >= this.sensorFault.until) this.sensorFault = null;
      return;
    }
    if (this.rng() > probability) return;
    const fields = ["motor_temp_c", "discharge_bar", "flow_m3h", "vibration_mms"];
    const field = fields[Math.floor(this.rng() * fields.length)];
    this.sensorFault = {
      field,
      frozenValue: null,
      until: nowMs + (20 + this.rng() * 90) * 1000,
    };
  }

  #applySensorFault(nowMs, telemetry) {
    if (!this.sensorFault) return;
    const f = this.sensorFault;
    if (f.frozenValue === null) f.frozenValue = telemetry[f.field];
    telemetry[f.field] = f.frozenValue;
  }

  goOffline(nowMs, durationMs) {
    this.offlineUntil = nowMs + durationMs;
  }

  /** ค่า health แบบหยาบที่คำนวณฝั่งอุปกรณ์ ช่วง 0..100 */
  get healthIndex() {
    const penalty =
      45 * this.wear.bearing +
      25 * this.wear.impeller +
      15 * this.wear.seal +
      (this.activeAlarm === "NONE" ? 0 : 6);
    return clamp(100 - penalty, 0, 100);
  }

  #event(nowMs, eventType, extra = {}) {
    return {
      event_id: randomUUID(),
      ts: new Date(nowMs + this.clockSkewMs).toISOString(),
      device_id: this.spec.device_code,
      asset_kind: "PUMP",
      station_id: this.spec.station_code,
      dma_id: this.spec.dma_code,
      area_id: this.spec.area_code,
      event_type: eventType,
      alarm_code: extra.alarm_code ?? null,
      from_status: extra.from_status ?? null,
      to_status: extra.to_status ?? null,
      detail: extra.detail ?? (extra.parts_replaced ? { parts_replaced: extra.parts_replaced } : {}),
    };
  }
}

// ------------------------------------------------------------- ฟังก์ชันช่วย

function hoursSince(isoDate) {
  if (!isoDate) return 0;
  return (Date.now() - new Date(isoDate).getTime()) / 3_600_000;
}
function clamp(v, lo, hi) {
  return Math.min(hi, Math.max(lo, v));
}
function clamp01(v) {
  return clamp(v, 0, 1);
}
function approach(current, target, step) {
  const diff = target - current;
  if (Math.abs(diff) <= step) return target;
  return current + Math.sign(diff) * step;
}
function noise(rng, amplitude) {
  return (rng() - 0.5) * 2 * amplitude;
}
function r1(v) {
  return Math.round(v * 10) / 10;
}
function r2(v) {
  return Math.round(v * 100) / 100;
}

module.exports = { Pump };
