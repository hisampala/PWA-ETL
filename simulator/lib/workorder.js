"use strict";

/**
 * ตัวสร้างใบสั่งงานซ่อม (work order) ฝั่ง CMMS
 *
 * งานประปามีสองสายที่ต่างกันโดยสิ้นเชิง:
 *
 *  - งานเครื่องจักรที่สถานีสูบจ่าย: CORRECTIVE เมื่อเครื่องทริป,
 *    PREDICTIVE เมื่อโมเดลการเสื่อมสภาพข้ามเกณฑ์วางแผน, PREVENTIVE ตามปฏิทิน
 *  - งานซ่อมท่อรั่วในเส้นท่อ: LEAK_REPAIR ซึ่งวัดผลเป็นปริมาณน้ำที่กู้คืนได้ต่อวัน
 *    ไม่ได้วัดเป็นเวลาที่เครื่องหยุด งานประเภทนี้คือที่มาของผลตอบแทนด้านน้ำสูญเสีย
 *
 * ใบสั่งงานหนึ่งใบถูกส่งออกหลายครั้งตามสถานะที่เปลี่ยน ทำให้ ETL ต้องรองรับ
 * เรกคอร์ดที่ถูกอัปเดตย้อนหลัง
 */
class WorkOrderBook {
  constructor(opts = {}) {
    this.rng = opts.rng ?? Math.random;
    this.seq = 1000;
    this.openByAsset = new Map(); // แมปรหัสสินทรัพย์ไปยังใบสั่งงานที่ยังเปิดอยู่
    this.preventiveEveryMs = opts.preventiveEveryMs ?? 10 * 60 * 1000;
    this.lastPreventiveMs = 0;
  }

  #next(type) {
    this.seq += 1;
    return `WO-${type[0]}${this.seq}`;
  }

  #open(nowMs, asset, fields) {
    if (this.openByAsset.has(asset.code)) return null;
    const wo = {
      schema_version: 3,
      wo_number: this.#next(fields.wo_type),
      asset_id: asset.code,
      asset_kind: asset.kind,
      dma_id: asset.dmaCode ?? null,
      area_id: asset.areaCode ?? null,
      wo_type: fields.wo_type,
      priority: fields.priority,
      alarm_code: fields.alarm_code ?? null,
      opened_at: new Date(nowMs).toISOString(),
      started_at: null,
      closed_at: null,
      labor_hours: null,
      part_cost_thb: null,
      labor_cost_thb: null,
      water_saved_m3_day: null,
      status: "OPEN",
    };
    this.openByAsset.set(asset.code, wo);
    return wo;
  }

  /**
   * @param {number} nowMs
   * @param {object[]} pumps รายการ instance ของ Pump
   * @param {object[]} dmas  รายการ instance ของ Dma
   * @returns {object[]} ข้อความใบสั่งงานที่ต้องส่งออกในรอบนี้
   */
  tick(nowMs, pumps, dmas) {
    const out = [];

    out.push(...this.#tickPumps(nowMs, pumps));
    out.push(...this.#tickLeaks(nowMs, dmas));

    // งานป้องกัน: อิงปฏิทิน ทำทีละเครื่อง
    if (nowMs - this.lastPreventiveMs > this.preventiveEveryMs) {
      this.lastPreventiveMs = nowMs;
      const candidates = pumps.filter((p) => !this.openByAsset.has(p.code) && p.state !== "FAULT");
      if (candidates.length) {
        const pump = candidates[Math.floor(this.rng() * candidates.length)];
        const created = this.#open(nowMs, this.#pumpAsset(pump), {
          wo_type: "PREVENTIVE",
          priority: "P4",
        });
        if (created) out.push({ ...created });
      }
    }

    return out;
  }

  #pumpAsset(pump) {
    return {
      code: pump.code,
      kind: "PUMP",
      dmaCode: pump.spec.dma_code,
      areaCode: pump.spec.area_code,
    };
  }

  #tickPumps(nowMs, pumps) {
    const out = [];
    for (const pump of pumps) {
      const wo = this.openByAsset.get(pump.code);

      if (wo) {
        if (wo.status === "OPEN" && pump.state === "MAINTENANCE") {
          wo.status = "IN_PROGRESS";
          wo.started_at = new Date(nowMs).toISOString();
          out.push({ ...wo });
        } else if (wo.status === "IN_PROGRESS" && pump.state !== "MAINTENANCE") {
          const laborHours = 0.5 + this.rng() * 3.5;
          wo.status = "CLOSED";
          wo.closed_at = new Date(nowMs).toISOString();
          wo.labor_hours = Math.round(laborHours * 10) / 10;
          wo.labor_cost_thb = Math.round(laborHours * 650);
          wo.part_cost_thb = Math.round(
            (wo.wo_type === "CORRECTIVE" ? 4000 : 1200) * (0.6 + this.rng() * 1.8),
          );
          out.push({ ...wo });
          this.openByAsset.delete(pump.code);
        }
        continue;
      }

      // งานแก้ไข: เครื่องทริปไปแล้ว
      if (pump.state === "FAULT") {
        const created = this.#open(nowMs, this.#pumpAsset(pump), {
          wo_type: "CORRECTIVE",
          priority: "P1",
          alarm_code: pump.activeAlarm,
        });
        if (created) out.push({ ...created });
        continue;
      }

      // งานเชิงพยากรณ์: การเสื่อมสภาพข้ามเกณฑ์ที่ใช้วางแผนแล้ว
      if (pump.wear.bearing > 0.78 || pump.wear.seal > 0.8 || pump.wear.impeller > 0.85) {
        const created = this.#open(nowMs, this.#pumpAsset(pump), {
          wo_type: "PREDICTIVE",
          priority: pump.spec.criticality === "A" ? "P2" : "P3",
          alarm_code: pump.wear.bearing > 0.78 ? "BEARING_WEAR" : "SEAL_LEAK",
        });
        if (created) out.push({ ...created });
      }
    }
    return out;
  }

  /**
   * งานซ่อมท่อรั่ว
   *
   * ท่อเมนแตกต้องออกใบสั่งงานทันทีเพราะกระทบผู้ใช้น้ำ
   * ส่วนน้ำรั่วพื้นฐานที่สะสมสูงเกินเกณฑ์ จะออกเป็นงานสำรวจหาจุดรั่วแบบวางแผนได้
   * ปริมาณน้ำที่กู้คืนได้ต่อวันคือผลลัพธ์ที่ใช้คิดความคุ้มค่าของงาน
   */
  #tickLeaks(nowMs, dmas) {
    const out = [];
    for (const dma of dmas) {
      const key = `LEAK-${dma.code}`;
      const wo = this.openByAsset.get(key);

      if (wo) {
        if (wo.status === "OPEN") {
          wo.status = "IN_PROGRESS";
          wo.started_at = new Date(nowMs).toISOString();
          out.push({ ...wo });
        } else if (wo.status === "IN_PROGRESS" && !dma.burst) {
          // ซ่อมเสร็จ: ลดน้ำรั่วพื้นฐานลง และบันทึกน้ำที่กู้คืนได้
          const before = dma.baseLeakM3h;
          dma.baseLeakM3h = before * (0.55 + this.rng() * 0.2);
          const savedM3Day = (before - dma.baseLeakM3h) * 24;
          const laborHours = 2 + this.rng() * 6;

          wo.status = "CLOSED";
          wo.closed_at = new Date(nowMs).toISOString();
          wo.labor_hours = Math.round(laborHours * 10) / 10;
          wo.labor_cost_thb = Math.round(laborHours * 750);
          wo.part_cost_thb = Math.round(3500 * (0.5 + this.rng() * 2.2));
          wo.water_saved_m3_day = Math.round(savedM3Day * 10) / 10;
          out.push({ ...wo });
          this.openByAsset.delete(key);
        }
        continue;
      }

      const asset = { code: key, kind: "DMA", dmaCode: dma.code, areaCode: dma.spec.area_code };

      if (dma.burst) {
        const created = this.#open(nowMs, asset, {
          wo_type: "LEAK_REPAIR",
          priority: "P1",
          alarm_code: "BURST_MAIN",
        });
        if (created) out.push({ ...created });
        continue;
      }

      // น้ำรั่วพื้นฐานเกิน 25% ของกำลังออกแบบ ถือว่าคุ้มที่จะส่งทีมสำรวจ
      if (dma.baseLeakM3h > dma.sim.design_flow_m3h * 0.25) {
        const created = this.#open(nowMs, asset, {
          wo_type: "LEAK_REPAIR",
          priority: "P2",
          alarm_code: "HIGH_NIGHT_FLOW",
        });
        if (created) out.push({ ...created });
      }
    }
    return out;
  }
}

module.exports = { WorkOrderBook };
