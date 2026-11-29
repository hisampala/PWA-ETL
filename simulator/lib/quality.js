"use strict";

const { randomUUID } = require("node:crypto");

// ความเร็วน้ำในเส้นท่อจ่ายโดยทั่วไปประมาณ 1 m/s = 3.6 km/h ใช้ประมาณเวลาเดินทางของน้ำ
const WATER_VELOCITY_KMH = 3.6;
// ค่าคงที่การสลายตัวของคลอรีนต่อชั่วโมง น้ำอุ่นและท่อเก่าสลายเร็วกว่า
// ระบบจ่ายน้ำที่ล้างท่อสม่ำเสมออยู่ราว 0.02-0.05 ต่อชั่วโมง
const CHLORINE_DECAY_PER_HOUR = 0.035;
// น้ำในถังเก็บน้ำใสผสมกัน อายุน้ำเฉลี่ยจึงน้อยกว่ารอบหมุนเวียนเต็มรอบ
const TANK_MIXING_FACTOR = 0.4;

/**
 * เครื่องวัดคุณภาพน้ำออนไลน์ตามจุดเก็บตัวอย่าง
 *
 * สองเรื่องที่ทำให้ข้อมูลชุดนี้สมจริงและเชื่อมกับส่วนอื่นของระบบ:
 *
 * 1. คลอรีนคงเหลือที่ปลาย DMA ต่ำกว่าที่สถานีเสมอ เพราะคลอรีนสลายตัวตามเวลาที่น้ำ
 *    เดินทาง เวลานั้นคิดจากระยะทางของจุดเก็บตัวอย่าง บวกเวลาที่น้ำค้างในถังเก็บน้ำใส
 *    ถังที่น้ำหมุนเวียนช้า (ถังใหญ่แต่จ่ายน้ำน้อย) ทำให้คลอรีนปลาย DMA ต่ำลงจริง ๆ
 *
 * 2. ความขุ่นพุ่งขึ้นเมื่อท่อเมนใน DMA นั้นแตกหรือเพิ่งซ่อมเสร็จ เพราะการเปลี่ยนทิศ
 *    การไหลทำให้ตะกอนที่เกาะผนังท่อหลุดออกมา ความสัมพันธ์นี้คือสิ่งที่พนักงานประปา
 *    ใช้ตัดสินว่าต้องระบายน้ำล้างเส้นท่อหลังซ่อมหรือไม่
 */
class QualitySensors {
  constructor(samplePoints, opts = {}) {
    this.rng = opts.rng ?? Math.random;
    this.points = samplePoints.map((spec) => ({
      spec,
      chlorine: spec.point_type === "OUTLET" ? 0.85 : 0.45,
      turbidity: 0.35,
      ph: 7.35,
      conductivity: 320,
      waterTempC: 28,
      turbidityDisturbance: 0,
      activeAlarms: new Set(),
      seq: 0,
    }));

    this.byDma = new Map();
    for (const p of this.points) {
      if (!this.byDma.has(p.spec.dma_code)) this.byDma.set(p.spec.dma_code, []);
      this.byDma.get(p.spec.dma_code).push(p);
    }

    // สภาวะของระบบจ่ายคลอรีนที่สถานี แยกตาม DMA
    this.dosing = new Map();
  }

  #dosingState(dmaCode) {
    if (!this.dosing.has(dmaCode)) {
      this.dosing.set(dmaCode, { targetMgL: 0.85, faultUntil: 0 });
    }
    return this.dosing.get(dmaCode);
  }

  /**
   * เก็บตัวอย่างน้ำของทุกจุดใน DMA หนึ่ง DMA
   *
   * @param {number} nowMs
   * @param {number} dtSeconds
   * @param {object} dma instance ของ Dma ใช้ดึงรอบหมุนเวียนน้ำในถังและสถานะท่อแตก
   * @returns {{samples: object[], events: object[]}}
   */
  sample(nowMs, dtSeconds, dma) {
    const points = this.byDma.get(dma.code) ?? [];
    if (points.length === 0) return { samples: [], events: [] };

    const dosing = this.#dosingState(dma.code);
    // ระบบจ่ายคลอรีนขัดข้องเป็นครั้งคราว เป็นเหตุของ alarm คลอรีนต่ำที่ร้ายแรงที่สุด
    if (nowMs < dosing.faultUntil) {
      dosing.targetMgL = 0.06;
    } else if (this.rng() < 0.00005) {
      dosing.faultUntil = nowMs + (150 + this.rng() * 400) * 1000;
      dosing.targetMgL = 0.06;
    } else {
      dosing.targetMgL = 0.78 + this.rng() * 0.18;
    }

    // เวลาที่น้ำค้างในถังเก็บน้ำใส = ปริมาตรวัดน้ำในถัง หารด้วยอัตราการจ่ายออก
    const turnoverHours = dma.inletFlowM3h > 1 ? dma.reservoirVolumeM3 / dma.inletFlowM3h : 12;

    const samples = [];
    const events = [];
    const outlet = points.find((p) => p.spec.point_type === "OUTLET");

    for (const point of points) {
      point.seq += 1;

      if (point.spec.point_type === "OUTLET") {
        point.chlorine = approach(point.chlorine, dosing.targetMgL, 0.03 * dtSeconds);
      } else {
        // คลอรีนสลายตัวตามเวลาเดินทางรวมเวลาค้างในถัง
        const travelHours = (point.spec.distance_from_station_km ?? 0) / WATER_VELOCITY_KMH;
        const residenceHours = Math.min(36, travelHours + turnoverHours * TANK_MIXING_FACTOR);
        const sourceChlorine = outlet ? outlet.chlorine : dosing.targetMgL;
        const target = sourceChlorine * Math.exp(-CHLORINE_DECAY_PER_HOUR * residenceHours);
        point.chlorine = approach(point.chlorine, target, 0.02 * dtSeconds);
      }
      point.chlorine = Math.max(0, point.chlorine * (1 + noise(this.rng, 0.02)));

      // ความขุ่น: ค่าพื้นฐานต่ำ แต่พุ่งเมื่อท่อแตกหรือเพิ่งซ่อม แล้วค่อย ๆ ลดลง
      if (dma.burst && point.turbidityDisturbance < 1) {
        point.turbidityDisturbance = 1;
      }
      if (point.turbidityDisturbance > 0) {
        point.turbidityDisturbance = Math.max(0, point.turbidityDisturbance - 0.0015 * dtSeconds);
      }
      const farFactor = point.spec.point_type === "FAR_POINT" ? 1.6 : 1.0;
      const turbidityTarget =
        (0.3 + point.turbidityDisturbance * 5.5) * farFactor * (1 + noise(this.rng, 0.12));
      point.turbidity = Math.max(0.05, approach(point.turbidity, turbidityTarget, 0.08 * dtSeconds));

      // pH เลื่อนช้า ๆ รอบค่ากลาง และมีช่วงที่ระบบปรับ pH เพี้ยน
      const phTarget = 7.35 + Math.sin(nowMs / 9_000_000) * 0.25;
      point.ph = approach(point.ph, phTarget, 0.004 * dtSeconds) + noise(this.rng, 0.01);
      if (this.rng() < 0.00002) point.ph += this.rng() < 0.5 ? -1.1 : 1.3;
      point.ph = clamp(point.ph, 5.0, 10.0);

      point.conductivity = clamp(
        approach(point.conductivity, 320 + Math.sin(nowMs / 20_000_000) * 60, 0.3 * dtSeconds) *
          (1 + noise(this.rng, 0.01)),
        120,
        2000,
      );

      const hour = new Date(nowMs).getHours();
      point.waterTempC = 27 + 2.5 * Math.sin(((hour - 14) / 24) * 2 * Math.PI) + noise(this.rng, 0.03) * 5;

      samples.push({
        schema_version: 3,
        msg_id: randomUUID(),
        seq: point.seq,
        point_id: point.spec.point_code,
        dma_id: point.spec.dma_code,
        area_id: point.spec.area_code,
        ts: new Date(nowMs).toISOString(),
        chlorine_mg_l: r2(point.chlorine),
        turbidity_ntu: r2(point.turbidity),
        ph: r2(point.ph),
        conductivity_us_cm: r1(point.conductivity),
        water_temp_c: r1(point.waterTempC),
      });

      this.#evaluateAlarms(nowMs, point, events);
    }

    return { samples, events };
  }

  /**
   * ยก alarm คุณภาพน้ำ โดยมีช่วง hysteresis กันการกระพริบไปมา
   * เกณฑ์ตรงกับ `dw.ref_quality_limit` ในฐานข้อมูล
   */
  #evaluateAlarms(nowMs, point, events) {
    this.#check(nowMs, point, events, "LOW_CHLORINE", point.chlorine < 0.2, point.chlorine > 0.24, {
      chlorine_mg_l: r2(point.chlorine),
    });
    this.#check(nowMs, point, events, "HIGH_CHLORINE", point.chlorine > 1.0, point.chlorine < 0.92, {
      chlorine_mg_l: r2(point.chlorine),
    });
    this.#check(nowMs, point, events, "HIGH_TURBIDITY", point.turbidity > 4.0, point.turbidity < 3.4, {
      turbidity_ntu: r2(point.turbidity),
    });
    this.#check(
      nowMs, point, events, "PH_OUT_OF_RANGE",
      point.ph < 6.5 || point.ph > 8.5,
      point.ph >= 6.7 && point.ph <= 8.3,
      { ph: r2(point.ph) },
    );
    this.#check(nowMs, point, events, "HIGH_CONDUCTIVITY", point.conductivity > 1200, point.conductivity < 1100, {
      conductivity_us_cm: r1(point.conductivity),
    });
  }

  #check(nowMs, point, events, alarmCode, raiseWhen, clearWhen, detail) {
    const active = point.activeAlarms.has(alarmCode);
    if (!active && raiseWhen) {
      point.activeAlarms.add(alarmCode);
      events.push(this.#event(nowMs, point, "ALARM_RAISED", alarmCode, detail));
    } else if (active && clearWhen) {
      point.activeAlarms.delete(alarmCode);
      events.push(this.#event(nowMs, point, "ALARM_CLEARED", alarmCode, {}));
    }
  }

  #event(nowMs, point, eventType, alarmCode, detail) {
    return {
      event_id: randomUUID(),
      ts: new Date(nowMs).toISOString(),
      device_id: point.spec.point_code,
      asset_kind: "SAMPLE_POINT",
      dma_id: point.spec.dma_code,
      area_id: point.spec.area_code,
      event_type: eventType,
      alarm_code: alarmCode,
      from_status: null,
      to_status: null,
      detail,
    };
  }
}

function approach(current, target, step) {
  const diff = target - current;
  if (Math.abs(diff) <= step) return target;
  return current + Math.sign(diff) * step;
}
function clamp(v, lo, hi) {
  return Math.min(hi, Math.max(lo, v));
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

module.exports = { QualitySensors };
