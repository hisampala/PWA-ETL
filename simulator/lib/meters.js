"use strict";

const { randomUUID } = require("node:crypto");

/**
 * มาตรวัดน้ำผู้ใช้ที่อ่านค่าอัตโนมัติ (AMI) อ่านค่าทุกชั่วโมง
 *
 * มาตรเหล่านี้เป็น "กลุ่มตัวอย่าง" ของผู้ใช้น้ำใน DMA นั้นจริง ๆ ไม่ได้เอามาคูณขยาย
 * ส่วนปริมาณน้ำจำหน่ายทั้ง DMA มาจากระบบ billing ซึ่งคิดจากประชากรทั้งหมด
 *
 * ข้อมูลระดับมาตรมีประโยชน์ต่างจากข้อมูลระดับ DMA: มันบอกได้ว่า
 *  - บ้านไหนมีน้ำไหลตลอด 24 ชั่วโมง ซึ่งคือสัญญาณท่อหรือชักโครกรั่วในบ้าน
 *  - บ้านไหนไม่มีน้ำไหลเลย ซึ่งอาจเป็นมาตรค้าง บ้านว่าง หรือมาตรถูกถอด
 *  - มาตรไหนวัดน้ำไหลย้อน ซึ่งเป็นปัญหาการติดตั้งและความปลอดภัยของน้ำ
 *
 * ค่าที่มาตรอ่านได้ถูกคูณด้วย accuracy_error_pct ซึ่งติดลบเสมอสำหรับมาตรเก่าและมาตรเล็ก
 * ส่วนต่างนี้คือน้ำสูญเสียทางธุรกิจ (apparent loss) ซึ่งต้องแยกออกจากน้ำสูญเสียทางกายภาพในเส้นท่อ
 */
class MeterFleet {
  constructor(meterSpecs, opts = {}) {
    this.rng = opts.rng ?? Math.random;
    this.meters = meterSpecs.map((spec, i) => {
      const r = this.rng();
      return {
        spec,
        // ตัวเลขหน้ามาตรแบบสะสม เริ่มจากค่าที่สมเหตุสมผลตามอายุมาตร
        indexM3: 200 + this.rng() * 2500,
        // ตัวคูณการใช้น้ำเฉพาะครัวเรือน บ้านคนเยอะใช้มากกว่าบ้านคนน้อย
        householdFactor: 0.45 + this.rng() * 1.4,
        // ประมาณ 6% ของผู้ใช้น้ำมีน้ำรั่วในบ้าน ซึ่งตรงกับสถิติของการประปาจริง
        houseLeakLph: r < 0.06 ? 1.5 + this.rng() * 9 : 0,
        // ประมาณ 3% เป็นบ้านว่างหรือมาตรค้าง
        isVacant: r >= 0.06 && r < 0.09,
        reverseProne: r >= 0.09 && r < 0.105,
        batteryPct: 55 + this.rng() * 45,
        lastHourKey: null,
        seq: 0,
      };
    });

    this.byDma = new Map();
    for (const meter of this.meters) {
      const code = meter.spec.dma_code;
      if (!this.byDma.has(code)) this.byDma.set(code, []);
      this.byDma.get(code).push(meter);
    }
  }

  /**
   * อ่านค่ามาตรทุกตัวใน DMA หนึ่ง DMA
   *
   * `consumption_m3` คือปริมาณน้ำของ "ช่วงเวลาที่ผ่านไปจริง" ตั้งแต่การอ่านครั้งก่อน
   * ไม่ใช่ตรึงไว้ที่ 1 ชั่วโมง เพราะรอบอ่านมาตรถูกย่อลงเพื่อให้ demo เห็นข้อมูลเร็ว
   * ถ้าตรึงไว้ชั่วโมงเดียว การรวมรายชั่วโมงใน warehouse จะนับเกินจริง
   * ส่วน `flow_lph` ยังเป็นอัตราต่อชั่วโมงเสมอ จึงเทียบกันได้ทุกรอบการอ่าน
   *
   * @param {number} nowMs
   * @param {object} dma             instance ของ Dma ใช้ดึงรูปแบบการใช้น้ำของ DMA
   * @param {number} intervalSeconds ช่วงเวลาที่ค่าอ่านนี้ครอบคลุม
   * @returns {object[]} ข้อความอ่านมาตร
   */
  read(nowMs, dma, intervalSeconds) {
    const meters = this.byDma.get(dma.code) ?? [];
    if (meters.length === 0) return [];

    const date = new Date(nowMs);
    const factor = dma.demandFactor(date);
    const hours = Math.max(0.0001, intervalSeconds / 3600);
    // การใช้น้ำเฉลี่ยต่อหนึ่งรายต่อหนึ่งชั่วโมง เป็นฐานเดียวกับที่ DMA ใช้
    const baseM3PerHour = dma.sim.litres_per_conn_day / 1000 / 24;

    const out = [];
    for (const meter of meters) {
      meter.seq += 1;
      const typeFactor =
        meter.spec.customer_type === "COMMERCIAL" ? 3.2
        : meter.spec.customer_type === "GOVERNMENT" ? 2.1
        : 1.0;

      const ratePerHour = meter.isVacant
        ? 0
        : baseM3PerHour * factor * meter.householdFactor * typeFactor * (1 + (this.rng() - 0.5) * 0.5);

      // น้ำรั่วในบ้านไหลตลอดเวลา ไม่ขึ้นกับว่าคนอยู่บ้านหรือไม่
      const leakRatePerHour = meter.houseLeakLph / 1000;
      const actualM3 = (ratePerHour + leakRatePerHour) * hours;

      // ค่าที่มาตรอ่านได้ ต่ำกว่าน้ำที่ไหลจริงตามความคลาดเคลื่อนของมาตร
      let registeredM3 = actualM3 * (1 + meter.spec.accuracy_error_pct / 100);

      const flags = [];
      if (meter.isVacant && leakRatePerHour === 0) flags.push("NO_FLOW");
      // น้ำไหลต่อเนื่องแม้ในช่วงที่ควรไม่มีการใช้น้ำ
      if (leakRatePerHour > 0 && leakRatePerHour >= (ratePerHour + leakRatePerHour) * 0.6) {
        flags.push("CONTINUOUS_FLOW");
      }
      if (meter.reverseProne && this.rng() < 0.08) {
        registeredM3 = -Math.abs(registeredM3) * 0.3;
        flags.push("REVERSE_FLOW");
      }
      // ใช้น้ำพุ่งผิดปกติ เช่น ล้างรถ เติมสระ หรือท่อแตกหลังมาตร
      if (this.rng() < 0.01) {
        registeredM3 *= 3 + this.rng() * 5;
        flags.push("SPIKE");
      }

      meter.batteryPct = Math.max(0, meter.batteryPct - 0.004);
      if (meter.batteryPct < 15) flags.push("BATTERY_LOW");

      meter.indexM3 += Math.max(0, registeredM3);

      out.push({
        schema_version: 3,
        msg_id: randomUUID(),
        seq: meter.seq,
        meter_id: meter.spec.meter_code,
        dma_id: meter.spec.dma_code,
        area_id: meter.spec.area_code,
        customer_type: meter.spec.customer_type,
        ts: date.toISOString(),
        interval_seconds: Math.round(intervalSeconds),
        index_m3: round(meter.indexM3, 3),
        consumption_m3: round(registeredM3, 4),
        // อัตราต่อชั่วโมง เทียบกันได้ไม่ว่ารอบอ่านจะสั้นหรือยาว
        flow_lph: round((registeredM3 / hours) * 1000, 1),
        battery_pct: round(meter.batteryPct, 1),
        meter_flags: flags,
      });
    }
    return out;
  }
}

function round(v, d) {
  const f = 10 ** d;
  return Math.round(v * f) / f;
}

module.exports = { MeterFleet };
