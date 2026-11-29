"use strict";

const { randomUUID } = require("node:crypto");

const BAR_TO_M = 10.197;
// เลขยกกำลังของความสัมพันธ์ระหว่างแรงดันกับอัตราน้ำรั่ว ตามหลัก FAVAD
// ท่อรั่วจริงมีค่าประมาณ 0.5 (รอยแตกคงรูป) ถึง 1.5 (รอยแตกยืดตัวได้) ใช้ค่ากลาง
const LEAK_PRESSURE_EXPONENT = 1.1;
const REFERENCE_PRESSURE_BAR = 2.5;

/**
 * รูปแบบการใช้น้ำรายวันของผู้ใช้แต่ละประเภท
 *
 * บ้านพักอาศัยมีสองยอดชัดเจน เช้าก่อนออกจากบ้านและค่ำหลังกลับบ้าน
 * อาคารพาณิชย์ใช้น้ำตามเวลาทำการ ส่วนชุมชนหนาแน่นยอดกว้างกว่าเพราะคนออกบ้านไม่พร้อมกัน
 * ตัวเลขเป็นตัวคูณของการใช้น้ำเฉลี่ยรายชั่วโมง เฉลี่ยทั้งวันต้องได้ประมาณ 1.0
 */
const DEMAND_PROFILES = {
  RESIDENTIAL: [
    0.35, 0.25, 0.20, 0.18, 0.25, 0.60, 1.55, 2.10, 1.70, 1.15, 0.95, 0.90,
    0.95, 0.85, 0.80, 0.85, 1.05, 1.45, 1.85, 1.70, 1.35, 1.00, 0.70, 0.45,
  ],
  DENSE_URBAN: [
    0.45, 0.32, 0.26, 0.24, 0.32, 0.70, 1.35, 1.80, 1.65, 1.25, 1.05, 1.00,
    1.05, 0.95, 0.90, 0.95, 1.10, 1.40, 1.70, 1.60, 1.35, 1.05, 0.78, 0.52,
  ],
  COMMERCIAL: [
    0.30, 0.22, 0.18, 0.18, 0.22, 0.45, 0.90, 1.45, 1.85, 1.95, 1.90, 1.80,
    1.70, 1.85, 1.90, 1.80, 1.55, 1.20, 0.85, 0.60, 0.48, 0.40, 0.35, 0.32,
  ],
  SUBURBAN: [
    0.32, 0.24, 0.20, 0.18, 0.26, 0.65, 1.60, 2.05, 1.60, 1.05, 0.88, 0.85,
    0.90, 0.82, 0.78, 0.85, 1.10, 1.55, 1.90, 1.75, 1.30, 0.95, 0.65, 0.42,
  ],
};

/**
 * หนึ่ง DMA พร้อมถังเก็บน้ำใสของสถานีที่จ่ายน้ำเข้า DMA นั้น
 *
 * โมเดลนี้คือหัวใจของ domain ประปา ประกอบด้วย
 *  - ความต้องการใช้น้ำของผู้ใช้ตามรูปแบบรายวันจริง
 *  - น้ำรั่วที่ขึ้นกับแรงดันตามหลัก FAVAD และโตขึ้นตามอายุท่อ
 *  - เหตุท่อเมนแตกแบบขั้นบันได ซึ่งทำให้น้ำเข้า DMA พุ่งและแรงดันตกพร้อมกัน
 *  - สมดุลมวลน้ำในเส้นท่อ ทำให้แรงดันเป็นผลลัพธ์ ไม่ใช่ค่าที่สุ่มขึ้นมา
 *  - ตัวควบคุมแรงดันที่สั่งเดินเครื่องสูบ (feed-forward จากความต้องการ + feedback จากแรงดัน)
 *  - มาตรวัดน้ำที่ทางเข้า DMA ซึ่งมีความคลาดเคลื่อนของตัวเอง
 *
 * ผลลัพธ์คือ water balance ที่ปิดได้จริง: น้ำเข้า DMA = น้ำที่ผู้ใช้ใช้ + น้ำที่ใช้โดยไม่ได้รับอนุญาต + น้ำรั่ว
 */
class Dma {
  constructor(dmaSpec, stationSpec, opts = {}) {
    this.spec = dmaSpec;
    this.station = stationSpec;
    this.sim = dmaSpec.sim;
    this.rng = opts.rng ?? Math.random;
    this.leakAccel = opts.leakAccel ?? 1500;

    // สภาวะของเส้นท่อ
    this.zonePressureBar = this.sim.target_pressure_bar;
    this.baseLeakM3h = this.sim.base_leak_m3h;
    this.burst = null; // { extraM3h, until, id }
    this.demandM3h = 0;
    this.leakM3h = 0;
    this.inletFlowM3h = 0;

    // ถังเก็บน้ำใสของสถานี เริ่มที่ประมาณ 72% ของความจุ
    this.reservoirVolumeM3 = stationSpec.reservoir_capacity_m3 * 0.72;
    this.transmissionInflowM3h = 0;
    this.transmissionDerateUntil = 0;

    // มาตรวัดน้ำที่ทางเข้า DMA
    this.bulkMeterErrorPct = (this.rng() - 0.5) * 3.0; // คลาดเคลื่อน ±1.5%
    this.bulkMeterTotalM3 = 10000 + this.rng() * 50000;

    // ตัวสะสมรายชั่วโมงสำหรับส่งให้ระบบ billing
    this.hourAccumulator = this.#newHourAccumulator();

    this.activeAlarms = new Set();
    this.valvePositionPct = 100;
    this.seq = 0;
  }

  get code() {
    return this.spec.dma_code;
  }

  #newHourAccumulator() {
    return {
      authorizedM3: 0,
      unauthorizedM3: 0,
      registeredM3: 0,
      billedM3: 0,
      unbilledAuthorizedM3: 0,
      leakM3: 0,
      systemInputM3: 0,
    };
  }

  /** ระดับน้ำในถังเป็นเมตร */
  get reservoirLevelM() {
    const pct = this.reservoirVolumeM3 / this.station.reservoir_capacity_m3;
    return pct * this.station.reservoir_height_m;
  }

  get reservoirPctFull() {
    return (100 * this.reservoirVolumeM3) / this.station.reservoir_capacity_m3;
  }

  /**
   * แรงดันด้านดูดที่เครื่องสูบได้รับ มาจากความสูงของน้ำในถังบวกแรงดันบรรยากาศที่ท่อดูด
   * ถังน้ำน้อยลง แรงดันด้านดูดก็ลดลง จนถึงจุดที่เครื่องสูบเสี่ยงคาวิเทชันและซีลไหม้
   */
  get suctionBar() {
    return Math.max(0, this.reservoirLevelM / BAR_TO_M + 0.12);
  }

  /** ตัวคูณความต้องการใช้น้ำของชั่วโมงนี้ ไล่ระหว่างชั่วโมงเพื่อให้เส้นกราฟลื่น */
  demandFactor(date) {
    const profile = DEMAND_PROFILES[this.spec.customer_profile] ?? DEMAND_PROFILES.RESIDENTIAL;
    const hour = date.getHours();
    const frac = date.getMinutes() / 60;
    const current = profile[hour];
    const next = profile[(hour + 1) % 24];
    let factor = current + (next - current) * frac;

    // วันหยุดคนอยู่บ้าน บ้านพักอาศัยใช้น้ำมากขึ้น อาคารพาณิชย์ใช้น้อยลง
    const weekend = date.getDay() === 0 || date.getDay() === 6;
    if (weekend) {
      factor *= this.spec.customer_profile === "COMMERCIAL" ? 0.55 : 1.08;
    }
    return Math.max(0.05, factor * (1 + (this.rng() - 0.5) * 0.06));
  }

  /**
   * ขั้นแรกของหนึ่ง tick: คำนวณความต้องการใช้น้ำและน้ำรั่ว แล้วออกคำสั่งว่าต้องจ่ายน้ำเท่าไร
   *
   * คืนค่าเป็นปริมาณน้ำที่ต้องจ่ายจริง (m3/h) ไม่ใช่สัญญาณ 0..1
   * เพราะตัวควบคุมสถานีต้องเอาไปเทียบกับกำลังของเครื่องสูบแต่ละตัวเพื่อจัดลำดับการเดินเครื่อง
   *
   * @returns {{commandM3h: number, requiredM3h: number, suctionBar: number}}
   */
  beginTick(nowMs, dtSeconds) {
    const date = new Date(nowMs);
    const spec = this.spec;
    const sim = this.sim;

    // ความต้องการใช้น้ำของผู้ใช้ทั้ง DMA
    const avgHourlyM3 = (spec.connection_count * sim.litres_per_conn_day) / 1000 / 24;
    this.demandM3h = avgHourlyM3 * this.demandFactor(date);

    // น้ำรั่วขึ้นกับแรงดัน: แรงดันสูงขึ้น น้ำรั่วออกมากขึ้น
    const pressureRatio = Math.max(0.05, this.zonePressureBar / REFERENCE_PRESSURE_BAR);
    const pressureDependentLeak = this.baseLeakM3h * Math.pow(pressureRatio, LEAK_PRESSURE_EXPONENT);
    this.leakM3h = pressureDependentLeak + (this.burst ? this.burst.extraM3h : 0);

    const requiredM3h = this.demandM3h + this.leakM3h;

    // ตัวควบคุมแรงดัน: feed-forward จากความต้องการ + feedback จากส่วนต่างแรงดัน
    // ส่วน feedback คูณด้วยความจุเส้นท่อต่อ 1 bar เพื่อแปลงหน่วย bar เป็น m3/h
    const pressureError = sim.target_pressure_bar - this.zonePressureBar;
    const feedbackM3h = pressureError * sim.network_storage_m3_per_bar * 12;
    const commandM3h = Math.max(0, requiredM3h + feedbackM3h);

    return { commandM3h, requiredM3h, suctionBar: this.suctionBar };
  }

  /**
   * ขั้นที่สองของหนึ่ง tick: รับผลที่เครื่องสูบทำได้จริง แล้วปิดสมดุลมวลน้ำ
   *
   * @param {number} pumpTotalFlowM3h ผลรวม flow ของเครื่องสูบที่เดินอยู่ในสถานีนี้
   * @returns {{flow: object, reservoir: object, events: object[]}}
   */
  endTick(nowMs, dtSeconds, pumpTotalFlowM3h) {
    const events = [];
    const sim = this.sim;
    const hours = dtSeconds / 3600;

    this.#advanceBurst(nowMs, dtSeconds, events);
    this.#advanceLeakGrowth(dtSeconds);

    // สมดุลมวลน้ำในเส้นท่อ: น้ำเข้า - น้ำออก ทำให้แรงดันขึ้นหรือลง
    // เส้นท่อที่มีแรงดันทำตัวเหมือนถังความจุเล็ก ๆ ค่า network_storage_m3_per_bar คือความจุนั้น
    this.inletFlowM3h = pumpTotalFlowM3h;
    const netM3h = pumpTotalFlowM3h - (this.demandM3h + this.leakM3h);
    this.zonePressureBar = clamp(
      this.zonePressureBar + (netM3h * hours) / sim.network_storage_m3_per_bar,
      0,
      6.5,
    );

    // แรงดันที่วัดได้ที่มาตรวัดน้ำเข้า DMA หักการสูญเสียแรงดันในเส้นท่อตามอัตราการไหลยกกำลังสอง
    const frictionLossBar = sim.friction_k * pumpTotalFlowM3h * pumpTotalFlowM3h;
    const measuredPressure = Math.max(0, this.zonePressureBar - frictionLossBar);

    this.#advanceReservoir(nowMs, dtSeconds, pumpTotalFlowM3h, events);
    this.#accumulateWaterBalance(hours);
    this.#evaluateAlarms(nowMs, measuredPressure, events);

    // มาตรวัดน้ำเข้า DMA มีความคลาดเคลื่อนของตัวเอง ทำให้ water balance ไม่ปิดสนิทเหมือนในตำรา
    const measuredFlow = Math.max(0, pumpTotalFlowM3h * (1 + this.bulkMeterErrorPct / 100));
    this.bulkMeterTotalM3 += (measuredFlow * dtSeconds) / 3600;

    this.seq += 1;
    const flow = {
      schema_version: 3,
      msg_id: randomUUID(),
      seq: this.seq,
      dma_id: this.spec.dma_code,
      area_id: this.spec.area_code,
      ts: new Date(nowMs).toISOString(),
      inlet_flow_m3h: r1(measuredFlow),
      inlet_total_m3: r1(this.bulkMeterTotalM3),
      zone_pressure_bar: r2(measuredPressure),
      min_pressure_bar: r2(Math.max(0, measuredPressure - frictionLossBar * 0.8)),
      valve_position_pct: r1(this.valvePositionPct),
    };

    const reservoir = {
      schema_version: 3,
      msg_id: randomUUID(),
      reservoir_id: this.station.reservoir_code,
      station_id: this.station.station_code,
      dma_id: this.spec.dma_code,
      area_id: this.spec.area_code,
      ts: new Date(nowMs).toISOString(),
      level_m: r2(this.reservoirLevelM),
      volume_m3: r1(this.reservoirVolumeM3),
      pct_full: r1(this.reservoirPctFull),
      inflow_m3h: r1(this.transmissionInflowM3h),
      outflow_m3h: r1(pumpTotalFlowM3h),
    };

    return { flow, reservoir, events };
  }

  #advanceBurst(nowMs, dtSeconds, events) {
    if (this.burst) {
      if (nowMs >= this.burst.until) {
        events.push(
          this.#event(nowMs, "DMA", this.spec.dma_code, "ALARM_CLEARED", {
            alarm_code: "BURST_MAIN",
          }),
        );
        this.lastRepairMs = nowMs;
        this.burst = null;
      }
      return;
    }

    // โอกาสเกิดท่อเมนแตกต่อหนึ่ง tick ท่อเก่าและแรงดันสูงเพิ่มความเสี่ยง
    const pressureStress = Math.max(0.5, this.zonePressureBar / REFERENCE_PRESSURE_BAR);
    if (this.rng() < this.sim.burst_rate_per_tick * pressureStress) {
      const extra = this.sim.design_flow_m3h * (0.15 + this.rng() * 0.45);
      this.burst = {
        id: randomUUID(),
        extraM3h: extra,
        // ซ่อมเสร็จใน 3-10 นาทีของเวลาจริง (ย่อจากหลายชั่วโมงในงานจริง)
        until: nowMs + (180 + this.rng() * 420) * 1000,
      };
      events.push(
        this.#event(nowMs, "DMA", this.spec.dma_code, "ALARM_RAISED", {
          alarm_code: "BURST_MAIN",
          detail: {
            extra_flow_m3h: r1(extra),
            zone_pressure_bar: r2(this.zonePressureBar),
            connections_affected: this.spec.connection_count,
          },
        }),
      );
    }
  }

  /** น้ำรั่วพื้นฐานโตขึ้นเรื่อย ๆ ตามอายุท่อ ถ้าไม่มีการซ่อมเชิงรุกก็จะโตไปตลอด */
  #advanceLeakGrowth(dtSeconds) {
    const years = (dtSeconds / 3600 / 24 / 365) * this.leakAccel;
    const growthPerYear = 0.12 + (this.spec.avg_pipe_age_years ?? 10) * 0.004;
    this.baseLeakM3h *= 1 + growthPerYear * years;
    // เพดานไว้ที่ 60% ของกำลังออกแบบ กันตัวเลขวิ่งหลุดความเป็นจริงตอนรันนาน ๆ
    this.baseLeakM3h = Math.min(this.baseLeakM3h, this.sim.design_flow_m3h * 0.6);
  }

  #advanceReservoir(nowMs, dtSeconds, outflowM3h, events) {
    const capacity = this.station.reservoir_capacity_m3;
    const pct = this.reservoirPctFull;

    // น้ำจากท่อส่งน้ำดิบ/น้ำประปาต้นทาง ควบคุมให้ระดับอยู่ช่วง 70-90%
    let inflowTarget = 0;
    if (pct < 70) inflowTarget = this.station.sim.transmission_capacity_m3h;
    else if (pct < 88) inflowTarget = this.station.sim.transmission_capacity_m3h * 0.6;

    // เหตุน้ำต้นทางมาน้อย เป็นสาเหตุจริงของการที่ถังลดและแรงดันตกตามมา
    if (nowMs < this.transmissionDerateUntil) {
      inflowTarget *= 0.2;
    } else if (this.rng() < 0.00004) {
      this.transmissionDerateUntil = nowMs + (240 + this.rng() * 360) * 1000;
    }

    this.transmissionInflowM3h = inflowTarget;
    const next = this.reservoirVolumeM3 + ((inflowTarget - outflowM3h) * dtSeconds) / 3600;

    if (next > capacity) {
      this.reservoirVolumeM3 = capacity;
      this.#raise(nowMs, "RESERVOIR", this.station.reservoir_code, "RESERVOIR_HIGH", events, {
        pct_full: r1(this.reservoirPctFull),
      });
    } else {
      this.reservoirVolumeM3 = Math.max(0, next);
      this.#clear(nowMs, "RESERVOIR", this.station.reservoir_code, "RESERVOIR_HIGH", events);
    }

    if (this.reservoirPctFull < 20) {
      this.#raise(nowMs, "RESERVOIR", this.station.reservoir_code, "RESERVOIR_LOW", events, {
        pct_full: r1(this.reservoirPctFull),
        hours_of_storage: r2(this.reservoirVolumeM3 / Math.max(1, outflowM3h)),
      });
    } else if (this.reservoirPctFull > 30) {
      this.#clear(nowMs, "RESERVOIR", this.station.reservoir_code, "RESERVOIR_LOW", events);
    }
  }

  /**
   * สะสม water balance ตามโครงสร้างของ IWA
   *
   *   น้ำเข้า DMA = น้ำที่ผู้ใช้ใช้อย่างถูกต้อง + น้ำที่ใช้โดยไม่ได้รับอนุญาต + น้ำรั่ว
   *   น้ำจำหน่าย = น้ำที่มาตรอ่านได้ หักส่วนที่ใช้ถูกต้องแต่ไม่เก็บเงิน
   *
   * ส่วนต่างระหว่างน้ำที่ผู้ใช้น้ำใช้จริงกับน้ำที่มาตรอ่านได้ คือน้ำสูญเสียทางธุรกิจ (apparent loss)
   * ซึ่งต้องแยกออกจากน้ำสูญเสียทางกายภาพ เพราะวิธีแก้ต่างกันคนละเรื่อง
   */
  #accumulateWaterBalance(hours) {
    const acc = this.hourAccumulator;
    const sim = this.sim;

    const authorized = this.demandM3h * hours;
    const unauthorized = authorized * (sim.unauthorized_pct / 100);
    const registered = authorized * (1 - sim.meter_under_reg_pct / 100);
    const unbilledAuthorized = registered * (sim.unbilled_authorized_pct / 100);

    acc.authorizedM3 += authorized;
    acc.unauthorizedM3 += unauthorized;
    acc.registeredM3 += registered;
    acc.unbilledAuthorizedM3 += unbilledAuthorized;
    acc.billedM3 += registered - unbilledAuthorized;
    acc.leakM3 += this.leakM3h * hours;
    acc.systemInputM3 += authorized + unauthorized + this.leakM3h * hours;
  }

  /** ปิดรอบชั่วโมงและคืนข้อความสำหรับระบบ billing แล้วรีเซ็ตตัวสะสม */
  drainBillingHour(nowMs) {
    const acc = this.hourAccumulator;
    this.hourAccumulator = this.#newHourAccumulator();
    return {
      schema_version: 3,
      billing_id: randomUUID(),
      dma_id: this.spec.dma_code,
      area_id: this.spec.area_code,
      ts: new Date(nowMs).toISOString(),
      billed_m3: r2(acc.billedM3),
      unbilled_authorized_m3: r2(acc.unbilledAuthorizedM3),
      active_connections: this.spec.connection_count,
    };
  }

  #evaluateAlarms(nowMs, measuredPressure, events) {
    if (measuredPressure < this.spec.service_min_pressure_bar) {
      this.#raise(nowMs, "DMA", this.spec.dma_code, "LOW_ZONE_PRESSURE", events, {
        zone_pressure_bar: r2(measuredPressure),
        service_min_pressure_bar: this.spec.service_min_pressure_bar,
        connections_affected: this.spec.connection_count,
      });
    } else if (measuredPressure > this.spec.service_min_pressure_bar * 1.15) {
      this.#clear(nowMs, "DMA", this.spec.dma_code, "LOW_ZONE_PRESSURE", events);
    }
  }

  #raise(nowMs, assetKind, assetCode, alarmCode, events, detail = {}) {
    const key = `${assetCode}|${alarmCode}`;
    if (this.activeAlarms.has(key)) return;
    this.activeAlarms.add(key);
    events.push(this.#event(nowMs, assetKind, assetCode, "ALARM_RAISED", { alarm_code: alarmCode, detail }));
  }

  #clear(nowMs, assetKind, assetCode, alarmCode, events) {
    const key = `${assetCode}|${alarmCode}`;
    if (!this.activeAlarms.has(key)) return;
    this.activeAlarms.delete(key);
    events.push(this.#event(nowMs, assetKind, assetCode, "ALARM_CLEARED", { alarm_code: alarmCode }));
  }

  #event(nowMs, assetKind, assetCode, eventType, extra = {}) {
    return {
      event_id: randomUUID(),
      ts: new Date(nowMs).toISOString(),
      device_id: assetCode,
      asset_kind: assetKind,
      dma_id: this.spec.dma_code,
      area_id: this.spec.area_code,
      event_type: eventType,
      alarm_code: extra.alarm_code ?? null,
      from_status: null,
      to_status: null,
      detail: extra.detail ?? {},
    };
  }
}

function clamp(v, lo, hi) {
  return Math.min(hi, Math.max(lo, v));
}
function r1(v) {
  return Math.round(v * 10) / 10;
}
function r2(v) {
  return Math.round(v * 100) / 100;
}

module.exports = { Dma, DEMAND_PROFILES };
