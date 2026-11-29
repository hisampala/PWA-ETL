"use strict";

// จุดอ้างอิงวันติดตั้งสินทรัพย์ ตั้งเป็นค่าคงที่โดยตั้งใจ (ใช้ใน isoDateYearsAgo)
//
// ประกาศไว้บนสุดของไฟล์ เพราะรายการสินทรัพย์ถูกสร้างตอนโหลดโมดูล
// ซึ่งเกิดก่อนบรรทัดท้ายไฟล์ ถ้าประกาศไว้ล่างจะได้
//   ReferenceError: Cannot access 'ASSET_EPOCH' before initialization
//
// เดิมใช้ new Date() ทำให้ install_date ของทุกเครื่องเลื่อนไปวันละ 1 วัน
// ข้อมูลหลักที่เปลี่ยนทุกวันทำให้ dim_device (SCD Type 2) สร้างเวอร์ชันใหม่
// ของทุกอุปกรณ์ทุกวัน (300 แถวต่อวัน) และในวันที่เปลี่ยนเวอร์ชัน
// จะมี device_sk สองตัวที่ device_code เดียวกันมีข้อมูลในวันเดียวกัน
// ทำให้ mart ที่ ON CONFLICT (date_sk, device_code) ล้มทั้งวันด้วย
//   psycopg.errors.CardinalityViolation:
//   ON CONFLICT DO UPDATE command cannot affect row a second time
//
// วันติดตั้งของสินทรัพย์จริงไม่เปลี่ยน จึงต้องเป็นค่าคงที่
const ASSET_EPOCH = "2026-11-01";

/**
 * ข้อมูลหลักของสินทรัพย์ (asset master) ของระบบประปา — สร้างด้วย generator
 *
 * ไฟล์นี้ทำหน้าที่เป็น "ระบบต้นทางของความจริง" ที่ simulator ส่งออกทาง topic `asset/master`
 * ทุกอย่างปลายทาง (dimension, เกณฑ์ alarm, อัตราค่าไฟ, สูตร UARL) คำนวณต่อจากข้อมูลชุดนี้
 * warehouse จึงไม่ต้อง hardcode ความรู้เรื่องสินทรัพย์ไว้ในตัวเอง
 *
 * ลำดับชั้น: เขตจ่ายน้ำ → DMA → สถานีสูบจ่าย (พร้อมถังเก็บน้ำใส) → เครื่องสูบ
 * DMA (District Metered Area) คือพื้นที่จ่ายน้ำที่ปิดล้อมและมีมาตรวัดน้ำที่ทางเข้า
 * เป็นหน่วยพื้นฐานที่การประปาทั่วโลกใช้คิด water balance และหาน้ำสูญเสีย
 *
 * จำนวน DMA ปรับได้ด้วย env `DMA_COUNT` (ค่าเริ่มต้น 100)
 * สี่ DMA แรกเป็น DMA ที่ตั้งค่าไว้ด้วยมือ เพื่อให้มีตัวอย่างที่อ่านเข้าใจง่าย
 * ส่วนที่เหลือ generator สร้างต่อให้ครบ โดยสุ่มแบบมี seed คงที่
 * การรันแต่ละครั้งจึงได้ชุดสินทรัพย์เดิมเสมอ ทำให้ผลการวิเคราะห์เทียบกันได้
 *
 * ข้อจำกัดของโมเดลที่ตั้งใจเลือก: หนึ่งสถานีสูบจ่ายต่อหนึ่ง DMA
 * ของจริงหลาย DMA มักใช้สถานีร่วมกัน แต่การแยกสถานีต่อ DMA ทำให้ไฮดรอลิกของแต่ละ DMA
 * เป็นอิสระต่อกัน ซึ่งทำให้ตัวเลข NRW และแรงดันของแต่ละ DMA ตีความได้ตรงไปตรงมา
 */

const DMA_COUNT = Math.max(1, parseInt(process.env.DMA_COUNT, 10) || 100);
const AMI_METERS_PER_DMA = Math.max(1, parseInt(process.env.AMI_METERS_PER_DMA, 10) || 40);
const PUMPS_PER_STATION = 3;

/** PRNG แบบ mulberry32 ให้ค่าซ้ำได้จาก seed เดียวกัน ทำให้ demo ทำซ้ำได้ */
function seeded(seed) {
  let a = seed >>> 0;
  return function next() {
    a = (a + 0x6d2b79f5) >>> 0;
    let t = a;
    t = Math.imul(t ^ (t >>> 15), t | 1);
    t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

// --------------------------------------------------------------- เขตจ่ายน้ำ

const AREA_TEMPLATES = [
  { code: "AREA-01", name: "เขตจ่ายน้ำบางเขน", province: "กรุงเทพมหานคร", region: "กรุงเทพฯ ตอนเหนือ", tariff_kwh: 4.18, cost_m3: 9.5, price_m3: 14.0 },
  { code: "AREA-02", name: "เขตจ่ายน้ำนนทบุรีใต้", province: "นนทบุรี", region: "ปริมณฑล", tariff_kwh: 4.55, cost_m3: 10.2, price_m3: 15.5 },
  { code: "AREA-03", name: "เขตจ่ายน้ำปทุมธานี", province: "ปทุมธานี", region: "ปริมณฑล", tariff_kwh: 4.35, cost_m3: 9.9, price_m3: 15.0 },
  { code: "AREA-04", name: "เขตจ่ายน้ำสมุทรปราการ", province: "สมุทรปราการ", region: "ปริมณฑล", tariff_kwh: 4.62, cost_m3: 10.8, price_m3: 16.2 },
  { code: "AREA-05", name: "เขตจ่ายน้ำนครปฐม", province: "นครปฐม", region: "ภาคกลาง", tariff_kwh: 4.28, cost_m3: 9.2, price_m3: 13.8 },
  { code: "AREA-06", name: "เขตจ่ายน้ำฉะเชิงเทรา", province: "ฉะเชิงเทรา", region: "ภาคตะวันออก", tariff_kwh: 4.48, cost_m3: 10.4, price_m3: 15.8 },
];

const SERVICE_AREAS = AREA_TEMPLATES.map((t) => ({
  area_code: t.code,
  area_name: t.name,
  province: t.province,
  region: t.region,
  timezone: "Asia/Bangkok",
  energy_tariff_thb_kwh: t.tariff_kwh,
  production_cost_thb_m3: t.cost_m3,
  tariff_thb_m3: t.price_m3,
}));

// --------------------------------------------------------------------- DMA

/**
 * แม่แบบของผู้ใช้น้ำแต่ละประเภท
 *
 * ค่าที่ต่างกันในนี้คือสิ่งที่ทำให้การวิเคราะห์น้ำสูญเสียมีความหมาย
 * DMA ชานเมืองมีท่อยาวต่อหนึ่งรายมากกว่า DMA เมืองหลายเท่า
 * น้ำรั่วต่อกิโลเมตรและ ILI ของสองแบบนี้จึงเทียบกันตรง ๆ ไม่ได้
 */
const PROFILE_TEMPLATES = {
  RESIDENTIAL: {
    litres_per_conn_day: [520, 700],
    mains_m_per_conn: [5.5, 8.5],
    service_m_per_conn: [8, 12],
    min_pressure_bar: 1.2,
    max_pressure_bar: 4.5,
    night_use_l_conn_h: 1.7,
    nrw_target_pct: 15,
  },
  DENSE_URBAN: {
    litres_per_conn_day: [460, 600],
    mains_m_per_conn: [4.0, 6.5],
    service_m_per_conn: [7, 11],
    min_pressure_bar: 1.0,
    max_pressure_bar: 4.0,
    night_use_l_conn_h: 2.1,
    nrw_target_pct: 18,
  },
  COMMERCIAL: {
    litres_per_conn_day: [1400, 2200],
    mains_m_per_conn: [6.0, 10.0],
    service_m_per_conn: [8, 13],
    min_pressure_bar: 1.8,
    max_pressure_bar: 5.0,
    night_use_l_conn_h: 4.5,
    nrw_target_pct: 12,
  },
  SUBURBAN: {
    litres_per_conn_day: [500, 660],
    mains_m_per_conn: [9.0, 15.0],
    service_m_per_conn: [10, 16],
    min_pressure_bar: 1.0,
    max_pressure_bar: 4.5,
    night_use_l_conn_h: 1.9,
    nrw_target_pct: 20,
  },
};

const PROFILE_ORDER = ["RESIDENTIAL", "DENSE_URBAN", "COMMERCIAL", "SUBURBAN"];

/** สี่ DMA แรกตั้งค่าด้วยมือ เพื่อให้มีตัวอย่างที่ชื่อและตัวเลขอ่านเข้าใจง่าย */
const SEED_DMAS = [
  {
    dma_code: "DMA-0101", dma_name: "บางเขน 1 — หมู่บ้านจัดสรร", area_code: "AREA-01",
    customer_profile: "RESIDENTIAL", connection_count: 1850, population_served: 5400,
    mains_length_km: 12.4, service_line_length_km: 18.5, avg_pipe_age_years: 14,
    ground_elevation_m: 4.0, service_min_pressure_bar: 1.2, service_max_pressure_bar: 4.5,
    legit_night_use_l_conn_h: 1.7, nrw_target_pct: 15.0,
    sim: {
      litres_per_conn_day: 620, design_flow_m3h: 180, base_leak_m3h: 7.5,
      target_pressure_bar: 2.6, network_storage_m3_per_bar: 3.2, friction_k: 0.000045,
      meter_under_reg_pct: 2.0, unauthorized_pct: 0.4, unbilled_authorized_pct: 0.5,
      burst_rate_per_tick: 0.00008,
    },
  },
  {
    dma_code: "DMA-0102", dma_name: "บางเขน 2 — ชุมชนหนาแน่น", area_code: "AREA-01",
    customer_profile: "DENSE_URBAN", connection_count: 3200, population_served: 11800,
    mains_length_km: 18.7, service_line_length_km: 32.0, avg_pipe_age_years: 27,
    ground_elevation_m: 2.5, service_min_pressure_bar: 1.0, service_max_pressure_bar: 4.0,
    legit_night_use_l_conn_h: 2.1, nrw_target_pct: 18.0,
    sim: {
      litres_per_conn_day: 540, design_flow_m3h: 260, base_leak_m3h: 21.0,
      target_pressure_bar: 2.2, network_storage_m3_per_bar: 4.5, friction_k: 0.00006,
      meter_under_reg_pct: 3.5, unauthorized_pct: 1.2, unbilled_authorized_pct: 0.6,
      burst_rate_per_tick: 0.00022,
    },
  },
  {
    dma_code: "DMA-0201", dma_name: "นนทบุรี 1 — อาคารสูงและพาณิชย์", area_code: "AREA-02",
    customer_profile: "COMMERCIAL", connection_count: 920, population_served: 3100,
    mains_length_km: 7.9, service_line_length_km: 9.2, avg_pipe_age_years: 9,
    ground_elevation_m: 3.0, service_min_pressure_bar: 1.8, service_max_pressure_bar: 5.0,
    legit_night_use_l_conn_h: 4.5, nrw_target_pct: 12.0,
    sim: {
      litres_per_conn_day: 1850, design_flow_m3h: 150, base_leak_m3h: 4.0,
      target_pressure_bar: 3.4, network_storage_m3_per_bar: 2.4, friction_k: 0.00005,
      meter_under_reg_pct: 1.2, unauthorized_pct: 0.3, unbilled_authorized_pct: 0.4,
      burst_rate_per_tick: 0.00006,
    },
  },
  {
    dma_code: "DMA-0202", dma_name: "นนทบุรี 2 — ชานเมือง", area_code: "AREA-02",
    customer_profile: "SUBURBAN", connection_count: 2400, population_served: 7600,
    mains_length_km: 26.5, service_line_length_km: 28.8, avg_pipe_age_years: 21,
    ground_elevation_m: 6.5, service_min_pressure_bar: 1.0, service_max_pressure_bar: 4.5,
    legit_night_use_l_conn_h: 1.9, nrw_target_pct: 20.0,
    sim: {
      litres_per_conn_day: 580, design_flow_m3h: 200, base_leak_m3h: 18.0,
      target_pressure_bar: 2.8, network_storage_m3_per_bar: 5.0, friction_k: 0.00008,
      meter_under_reg_pct: 2.8, unauthorized_pct: 0.7, unbilled_authorized_pct: 0.5,
      burst_rate_per_tick: 0.00018,
    },
  },
];

/**
 * สร้าง DMA หนึ่ง DMA จากแม่แบบประเภทผู้ใช้น้ำ และสุ่มค่าในช่วงที่สมเหตุสมผล
 *
 * ค่าที่ขับเรื่องน้ำสูญเสียผูกกันตามความเป็นจริง:
 *   ท่อยาวขึ้น + ท่อเก่าขึ้น → น้ำรั่วพื้นฐานมากขึ้น และโอกาสท่อแตกสูงขึ้น
 *   ท่อเก่าขึ้น → มาตรของผู้ใช้ก็มักเก่าตามไปด้วย → อ่านค่าได้ต่ำกว่าจริงมากขึ้น
 * ไม่ได้สุ่มแยกกันอิสระ เพราะจะได้ DMA ที่ท่อใหม่แต่รั่วเยอะ ซึ่งไม่เกิดในงานจริง
 */
function makeDma(index, areaCode, rng) {
  const profile = PROFILE_ORDER[index % PROFILE_ORDER.length];
  const t = PROFILE_TEMPLATES[profile];
  const pick = ([lo, hi]) => lo + rng() * (hi - lo);

  const connections = Math.round(
    profile === "COMMERCIAL" ? 350 + rng() * 950 : 600 + rng() * 3400,
  );
  const litresPerConnDay = Math.round(pick(t.litres_per_conn_day));
  const mainsKm = round((connections * pick(t.mains_m_per_conn)) / 1000, 2);
  const serviceKm = round((connections * pick(t.service_m_per_conn)) / 1000, 2);
  const pipeAge = Math.round(5 + rng() * 30);

  // น้ำรั่วพื้นฐาน: ยิ่งท่อยาวและยิ่งเก่า ยิ่งรั่วมาก
  // 0.35 m3/h ต่อกิโลเมตร เป็นระดับที่เครือข่ายท่อเก่าของไทยพบได้จริง
  const ageFactor = 0.45 + (pipeAge / 35) * 1.5;
  const baseLeak = round(mainsKm * 0.35 * ageFactor, 2);

  const avgHourly = (connections * litresPerConnDay) / 1000 / 24;
  // กำลังออกแบบเผื่อช่วงพีคประมาณ 2 เท่าของค่าเฉลี่ยรายชั่วโมง บวกน้ำรั่ว
  const designFlow = Math.round(avgHourly * 2.1 + baseLeak);

  return {
    dma_code: `DMA-${String(index).padStart(4, "0")}`,
    dma_name: `${areaCode.replace("AREA-", "DMA ")}-${String(index).padStart(4, "0")} — ${THAI_PROFILE[profile]}`,
    area_code: areaCode,
    customer_profile: profile,
    connection_count: connections,
    population_served: Math.round(connections * (2.6 + rng() * 1.4)),
    mains_length_km: mainsKm,
    service_line_length_km: serviceKm,
    avg_pipe_age_years: pipeAge,
    ground_elevation_m: round(1 + rng() * 25, 1),
    service_min_pressure_bar: t.min_pressure_bar,
    service_max_pressure_bar: t.max_pressure_bar,
    legit_night_use_l_conn_h: t.night_use_l_conn_h,
    nrw_target_pct: t.nrw_target_pct,
    sim: {
      litres_per_conn_day: litresPerConnDay,
      design_flow_m3h: designFlow,
      base_leak_m3h: baseLeak,
      target_pressure_bar: round(t.min_pressure_bar + 1.1 + rng() * 0.8, 2),
      // ความจุเส้นท่อต่อ 1 bar โตตามความยาวท่อ
      network_storage_m3_per_bar: round(1.5 + mainsKm * 0.18, 2),
      friction_k: round(0.00003 + rng() * 0.00006, 8),
      // มาตรเก่าตามอายุท่อ อ่านค่าได้ต่ำกว่าจริงมากขึ้น
      meter_under_reg_pct: round(0.8 + (pipeAge / 35) * 3.2, 2),
      unauthorized_pct: round(0.2 + rng() * 1.1, 2),
      unbilled_authorized_pct: round(0.3 + rng() * 0.5, 2),
      // โอกาสท่อแตกต่อหนึ่ง tick โตตามความยาวท่อและอายุท่อ
      burst_rate_per_tick: round((mainsKm / 20) * (pipeAge / 25) * 0.00012, 8),
    },
  };
}

const THAI_PROFILE = {
  RESIDENTIAL: "หมู่บ้านจัดสรร",
  DENSE_URBAN: "ชุมชนหนาแน่น",
  COMMERCIAL: "พาณิชย์และอาคารสูง",
  SUBURBAN: "ชานเมือง",
};

const DMAS = SEED_DMAS.slice(0, DMA_COUNT);
for (let i = DMAS.length; i < DMA_COUNT; i += 1) {
  const rng = seeded(0x5eed + i * 7919);
  const area = SERVICE_AREAS[i % SERVICE_AREAS.length].area_code;
  DMAS.push(makeDma(i + 1, area, rng));
}

// ----------------------------------------------------------- สถานีสูบจ่าย

/** รุ่นเครื่องสูบที่มีให้เลือก เรียงตามกำลัง เพื่อจับคู่กับกำลังที่ DMA ต้องการ */
const PUMP_CATALOG = [
  { model: "Ebara 3D 50-125", power_kw: 7.5, flow_m3h: 40, head_bar: 2.9 },
  { model: "Ebara 3D 50-160", power_kw: 11, flow_m3h: 55, head_bar: 3.0 },
  { model: "Wilo IL 80/160", power_kw: 15, flow_m3h: 75, head_bar: 3.2 },
  { model: "Grundfos NB 80-200", power_kw: 18.5, flow_m3h: 95, head_bar: 3.6 },
  { model: "Wilo IL 100/200", power_kw: 22, flow_m3h: 115, head_bar: 3.4 },
  { model: "KSB Etanorm 080-065", power_kw: 30, flow_m3h: 145, head_bar: 3.8 },
  { model: "Grundfos NK 125-250", power_kw: 37, flow_m3h: 185, head_bar: 4.2 },
  { model: "Sulzer AHLSTAR APP 43-200", power_kw: 45, flow_m3h: 230, head_bar: 4.6 },
];

/** เลือกรุ่นที่เล็กที่สุดที่ยังจ่ายน้ำได้ตามต้องการ เหมือนที่วิศวกรเลือกของจริง */
function selectPump(requiredFlowM3h) {
  return (
    PUMP_CATALOG.find((p) => p.flow_m3h >= requiredFlowM3h) ??
    PUMP_CATALOG[PUMP_CATALOG.length - 1]
  );
}

const STATIONS = DMAS.map((dma, i) => {
  const rng = seeded(0xb00b + i * 104729);
  const dailyM3 = (dma.connection_count * dma.sim.litres_per_conn_day) / 1000;
  // ถังเก็บน้ำใสจุประมาณ 35-55% ของการใช้น้ำหนึ่งวัน เป็นช่วงที่การประปาออกแบบกัน
  const capacity = Math.round((dailyM3 * (0.35 + rng() * 0.2)) / 50) * 50;
  const suffix = dma.dma_code.replace("DMA-", "");
  return {
    station_code: `PS-${suffix}`,
    station_name: `สถานีสูบจ่าย ${dma.dma_name.split(" — ")[0]}`,
    dma_code: dma.dma_code,
    area_code: dma.area_code,
    station_type: "BOOSTER",
    reservoir_code: `RES-${suffix}`,
    reservoir_capacity_m3: Math.max(300, capacity),
    reservoir_height_m: round(4.5 + rng() * 2, 1),
    sim: {
      // ท่อส่งน้ำต้นทางจ่ายได้มากกว่ากำลังสูบของ DMA เล็กน้อย
      transmission_capacity_m3h: Math.round(dma.sim.design_flow_m3h * 1.25),
    },
  };
});

// ------------------------------------------------------------- เครื่องสูบ

/**
 * เครื่องสูบสามตัวต่อสถานี ตามแผน duty-standby ของจริง
 * สองตัวแรกรับภาระหลัก ตัวที่สามเล็กกว่าและเดินเฉพาะช่วงพีค
 *
 * `wear_rate` และ `install_date` เป็นตัวขับโมเดลการเสื่อมสภาพ
 * สองค่านี้คือเหตุผลที่ข้อมูลระยะยาวมีเรื่องราว ไม่ใช่สัญญาณรบกวนแบน ๆ
 */
/**
 * เกณฑ์ความสั่นตาม ISO 10816-7:2009 (เครื่องสูบ rotodynamic กำลังเกิน 1 kW)
 *
 * มาตรฐานแยกเกณฑ์ตาม category และกำลังพิกัด ไม่ใช่ค่าเดียวทุกเครื่อง
 * warn = ขอบโซน B/C (เลยจุดที่เดินต่อเนื่องระยะยาวได้)
 * alarm = ขอบโซน C/D (ความสั่นรุนแรงพอจะทำให้เครื่องเสียหาย)
 *
 * ตารางเดียวกันนี้อยู่ใน etl/sql/012_helpers.sql ซึ่งถือเป็นต้นฉบับ
 * ที่นี่มีเพราะ asset master ของจริงเป็นฝ่ายส่งเกณฑ์มาให้ warehouse
 * ถ้าแก้ค่าในไฟล์นี้ ต้องแก้ 012_helpers.sql และ docs/references/03-hydraulics-pumps.md ด้วย
 */
function isoVibLimits(criticality, powerKw) {
  const category1 = String(criticality || "C").toUpperCase() === "A";
  const above200kw = (powerKw || 0) > 200;
  if (category1) {
    return above200kw ? { warn: 5.0, alarm: 7.6 } : { warn: 4.0, alarm: 6.6 };
  }
  return above200kw ? { warn: 6.1, alarm: 9.5 } : { warn: 5.1, alarm: 8.5 };
}

const DEVICES = [];
STATIONS.forEach((station, si) => {
  const dma = DMAS[si];
  const rng = seeded(0xc0ffee + si * 15485863);
  // สองตัวหลักต้องครอบกำลังออกแบบได้โดยไม่ต้องใช้ตัวสำรอง
  const mainSpec = selectPump(dma.sim.design_flow_m3h * 0.55);
  const standbySpec = selectPump(dma.sim.design_flow_m3h * 0.3);

  for (let p = 0; p < PUMPS_PER_STATION; p += 1) {
    const isStandby = p === PUMPS_PER_STATION - 1;
    const spec = isStandby ? standbySpec : mainSpec;
    const suffix = station.station_code.replace("PS-", "");
    const installYearsAgo = 1 + Math.floor(rng() * 8);
    const criticality = isStandby ? "C" : p === 0 ? "A" : "B";
    const vib = isoVibLimits(criticality, spec.power_kw);
    DEVICES.push({
      device_code: `PMP-${suffix}-${String(p + 1).padStart(2, "0")}`,
      device_name: `PMP-${suffix}-${String(p + 1).padStart(2, "0")} ${spec.model.split(" ")[0]}`,
      station_code: station.station_code,
      dma_code: station.dma_code,
      area_code: station.area_code,
      manufacturer: spec.model.split(" ")[0],
      model: spec.model,
      criticality,
      rated_power_kw: spec.power_kw,
      rated_flow_m3h: spec.flow_m3h,
      rated_head_bar: round(spec.head_bar + (dma.sim.target_pressure_bar - 2.6) * 0.5, 2),
      install_date: isoDateYearsAgo(installYearsAgo),
      overhaul_date: null,
      // เกณฑ์ alarm ปรับตามความสำคัญของเครื่อง เหมือนที่ตั้งกันในหน้างานจริง
      temp_warn_c: 75,
      temp_alarm_c: 90,
      // เครื่องหลักตัวแรกเป็น criticality A จึงได้เกณฑ์ ISO Category 1 ที่เข้มกว่า
      vib_warn_mms: vib.warn,
      vib_alarm_mms: vib.alarm,
      current_warn_a: round(ratedCurrent(spec.power_kw) * 1.15, 1),
      // แรงดันด้านดูดต่ำสุดที่ยอมรับได้ ต่ำกว่านี้เสี่ยงซีลไหม้
      suction_min_bar: 0.25,
      rated_current_a: round(ratedCurrent(spec.power_kw), 1),
      // เครื่องเก่ากว่าเสื่อมเร็วกว่า และมีความต่างรายตัวเพื่อให้ไม่เสียพร้อมกันหมด
      wear_rate: round(0.4 + (installYearsAgo / 8) * 1.4 + rng() * 0.5, 2),
    });
  }
});

// ------------------------------------------------------ จุดเก็บตัวอย่างน้ำ

/**
 * สองจุดต่อ DMA — จุด OUTLET ที่สถานี และจุด FAR_POINT ที่ปลาย DMA
 * ระยะทางเป็นตัวอธิบายว่าทำไมคลอรีนคงเหลือที่ปลาย DMA ต่ำกว่าที่สถานี
 * DMA ที่ท่อยาวกว่าจะมีจุดปลาย DMA ไกลกว่า คลอรีนจึงสลายตัวมากกว่า
 */
const SAMPLE_POINTS = DMAS.flatMap((dma) => {
  const suffix = dma.dma_code.replace("DMA-", "");
  const farKm = round(Math.min(9, 1.2 + dma.mains_length_km * 0.16), 2);
  return [
    {
      point_code: `WQ-${suffix}-OUT`,
      point_name: `${dma.dma_name.split(" — ")[0]} — ทางออกสถานี`,
      dma_code: dma.dma_code,
      area_code: dma.area_code,
      point_type: "OUTLET",
      distance_from_station_km: 0,
    },
    {
      point_code: `WQ-${suffix}-FAR`,
      point_name: `${dma.dma_name.split(" — ")[0]} — ปลาย DMA`,
      dma_code: dma.dma_code,
      area_code: dma.area_code,
      point_type: "FAR_POINT",
      distance_from_station_km: farKm,
    },
  ];
});

// -------------------------------------------------------- มาตรวัดน้ำผู้ใช้ AMI

/**
 * มาตรวัดน้ำผู้ใช้ที่อ่านค่าอัตโนมัติ (AMI) จำนวน AMI_METERS_PER_DMA ตัวต่อ DMA
 *
 * ของจริงยังไม่มีการประปาที่ติด AMI ครบทุกราย มาตรชุดนี้จึงเป็น "กลุ่มตัวอย่าง"
 * ที่เป็นสมาชิกของประชากรผู้ใช้น้ำใน DMA นั้นจริง ๆ (ไม่ได้เอามาคูณขยาย)
 * ส่วนปริมาณน้ำที่ออกใบแจ้งหนี้ทั้ง DMA มาจากระบบ billing แยก topic
 *
 * ขนาดและอายุมาตรสำคัญ เพราะมาตรเล็กที่น้ำไหลช้าและมาตรเก่าจะอ่านค่าได้ต่ำกว่าจริง
 * ความคลาดเคลื่อนนี้คือน้ำสูญเสียทางธุรกิจ (apparent loss) ซึ่งต้องแยกออกจากน้ำสูญเสียทางกายภาพ
 */
const CUSTOMER_METERS = DMAS.flatMap((dma, di) => {
  const suffix = dma.dma_code.replace("DMA-", "");
  const rng = seeded(0xfeed + di * 2654435761);
  return Array.from({ length: AMI_METERS_PER_DMA }, (_, i) => {
    const seq = String(i + 1).padStart(4, "0");
    const roll = rng();
    const customerType =
      dma.customer_profile === "COMMERCIAL"
        ? roll < 0.6 ? "COMMERCIAL" : roll < 0.7 ? "GOVERNMENT" : "RESIDENTIAL"
        : roll < 0.08 ? "COMMERCIAL" : roll < 0.11 ? "GOVERNMENT" : "RESIDENTIAL";
    const sizeMm =
      customerType === "RESIDENTIAL" ? (rng() < 0.15 ? 20 : 15) : rng() < 0.4 ? 50 : 25;
    // มาตรมักเก่าไปพร้อมกับท่อใน DMA นั้น
    const ageYears = Math.max(1, Math.round(dma.avg_pipe_age_years * (0.3 + rng() * 0.7)));
    const errorPct = -(0.4 + ageYears * 0.18 + (sizeMm <= 15 ? 0.9 : 0.2));
    return {
      meter_code: `MTR-${suffix}-${seq}`,
      dma_code: dma.dma_code,
      area_code: dma.area_code,
      customer_type: customerType,
      meter_size_mm: sizeMm,
      meter_brand: ["Sensus", "Itron", "Zenner", "Asahi"][Math.floor(rng() * 4)],
      install_date: isoDateYearsAgo(ageYears),
      accuracy_error_pct: round(errorPct, 2),
      is_active: true,
    };
  });
});

// ------------------------------------------------------------- ฟังก์ชันช่วย

/** กระแสพิกัดของมอเตอร์สามเฟส 400 V ที่ pf 0.86 และประสิทธิภาพ 0.92 */
function ratedCurrent(kw) {
  return (kw * 1000) / (Math.sqrt(3) * 400 * 0.86 * 0.92);
}

/** วันติดตั้งย้อนหลังจาก ASSET_EPOCH (ค่าคงที่ที่ประกาศบนสุดของไฟล์) */
function isoDateYearsAgo(years) {
  const d = new Date(`${ASSET_EPOCH}T00:00:00Z`);
  d.setUTCFullYear(d.getUTCFullYear() - years);
  return d.toISOString().slice(0, 10);
}

function round(v, d) {
  const f = 10 ** d;
  return Math.round(v * f) / f;
}

module.exports = {
  SERVICE_AREAS,
  DMAS,
  STATIONS,
  DEVICES,
  SAMPLE_POINTS,
  CUSTOMER_METERS,
  AMI_METERS_PER_DMA,
  DMA_COUNT,
  PUMPS_PER_STATION,
};
