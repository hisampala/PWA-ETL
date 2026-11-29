"use strict";

/**
 * ตัวใส่ข้อมูลสกปรก (dirty-data injector)
 *
 * ข้อมูล SCADA ของจริงไม่สะอาด: gateway ส่งซ้ำ เครือข่ายสลับลำดับ เซ็นเซอร์ส่ง string หรือ null
 * และบั๊กการ scale ที่ PLC ก็ทำให้ได้ค่าที่เป็นไปไม่ได้
 * ฝั่ง ETL มีชั้นตรวจคุณภาพข้อมูลอยู่ ตัว generator จึงต้องป้อนของเสียให้มันจับ
 *
 * อัตราของข้อบกพร่องทุกชนิดตั้งค่าได้ ค่า default อยู่ในระดับที่เหมือนงานจริงแต่ยังเห็นชัด
 * ถ้าต้องการข้อมูลสะอาด 100% ให้ตั้ง CHAOS=0
 */

// ชุดค่าวัดของแต่ละชนิดข้อความ ใช้เลือกว่าจะไปทำให้ field ไหนเสีย
const FIELD_SETS = {
  pump: [
    "suction_bar",
    "discharge_bar",
    "flow_m3h",
    "motor_temp_c",
    "current_amp",
    "voltage_v",
    "power_kw",
    "vibration_mms",
    "rpm",
  ],
  dma: ["inlet_flow_m3h", "inlet_total_m3", "zone_pressure_bar", "min_pressure_bar"],
  quality: ["chlorine_mg_l", "turbidity_ntu", "ph", "conductivity_us_cm", "water_temp_c"],
  reservoir: ["level_m", "volume_m3", "pct_full", "inflow_m3h", "outflow_m3h"],
};

const NUMERIC_FIELDS = FIELD_SETS.pump;

const DEFAULT_RATES = {
  drop: 0.002,            // ข้อความหายไปเลย ไม่ถึงปลายทาง
  duplicate: 0.006,       // gateway ส่ง msg_id เดิมซ้ำ
  late: 0.012,            // มาถึงผิดลำดับ ช้าตั้งแต่ไม่กี่วินาทีถึงหลายนาที
  nullField: 0.005,       // ค่าวัดบางตัวมาเป็น null
  stringNumber: 0.006,    // ค่าตัวเลขถูกส่งมาเป็น string
  outOfRange: 0.003,      // บั๊กการ scale ที่ PLC เช่นอุณหภูมิ 9999
  negative: 0.002,        // ค่าติดลบที่เป็นไปไม่ได้ทางกายภาพ
  missingDevice: 0.0008,  // topic มีชื่ออุปกรณ์ แต่ใน payload ไม่มี
  truncatedPayload: 0.001, // ค่าวัดหายไปครึ่งหนึ่ง
};

class Chaos {
  constructor(opts = {}) {
    this.enabled = opts.enabled ?? true;
    this.scale = opts.scale ?? 1;
    this.rates = { ...DEFAULT_RATES, ...(opts.rates ?? {}) };
    this.rng = opts.rng ?? Math.random;
    this.stats = Object.fromEntries(Object.keys(this.rates).map((k) => [k, 0]));
    this.stats.clean = 0;
  }

  #hit(rate) {
    return this.rng() < rate * this.scale;
  }

  #pickField(fields) {
    return fields[Math.floor(this.rng() * fields.length)];
  }

  /**
   * @param {object} telemetry payload สะอาดที่ได้จากโมเดล
   * @param {string} kind       ชนิดข้อความ: pump | dma | quality | reservoir
   * @returns {{payload: object, delayMs: number}[]} ข้อความที่จะส่งออก ตั้งแต่ 0 ข้อความขึ้นไป
   */
  process(telemetry, kind = "pump") {
    const fields = FIELD_SETS[kind] ?? FIELD_SETS.pump;
    if (!this.enabled) {
      this.stats.clean += 1;
      return [{ payload: telemetry, delayMs: 0 }];
    }

    if (this.#hit(this.rates.drop)) {
      this.stats.drop += 1;
      return [];
    }

    const payload = { ...telemetry };
    let dirty = false;

    if (this.#hit(this.rates.nullField)) {
      payload[this.#pickField(fields)] = null;
      this.stats.nullField += 1;
      dirty = true;
    }
    if (this.#hit(this.rates.stringNumber)) {
      const f = this.#pickField(fields);
      payload[f] = String(payload[f]);
      this.stats.stringNumber += 1;
      dirty = true;
    }
    if (this.#hit(this.rates.outOfRange)) {
      const f = this.#pickField(fields);
      payload[f] = this.rng() < 0.5 ? 9999.9 : 32767;
      this.stats.outOfRange += 1;
      dirty = true;
    }
    if (this.#hit(this.rates.negative)) {
      const f = this.#pickField(fields);
      payload[f] = -Math.abs(Number(payload[f]) || 1) - 5;
      this.stats.negative += 1;
      dirty = true;
    }
    if (this.#hit(this.rates.missingDevice)) {
      for (const key of ["device_id", "dma_id", "point_id", "reservoir_id"]) {
        if (key in payload) {
          delete payload[key];
          break;
        }
      }
      this.stats.missingDevice += 1;
      dirty = true;
    }
    if (this.#hit(this.rates.truncatedPayload)) {
      for (const f of fields.slice(Math.ceil(fields.length / 2))) delete payload[f];
      this.stats.truncatedPayload += 1;
      dirty = true;
    }
    if (!dirty) this.stats.clean += 1;

    const messages = [];
    const lateDelay = this.#hit(this.rates.late)
      ? Math.floor(5000 + this.rng() * 175000) // ช้า 5 วินาที ถึง 3 นาที
      : 0;
    if (lateDelay > 0) this.stats.late += 1;
    messages.push({ payload, delayMs: lateDelay });

    if (this.#hit(this.rates.duplicate)) {
      this.stats.duplicate += 1;
      messages.push({ payload: { ...payload }, delayMs: lateDelay + Math.floor(this.rng() * 4000) });
    }
    return messages;
  }

  summary() {
    return { ...this.stats };
  }
}

module.exports = { Chaos, DEFAULT_RATES, NUMERIC_FIELDS, FIELD_SETS };
