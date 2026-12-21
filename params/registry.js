// Generated from params/registry.yaml by node scripts/build-registry.mjs
(function (root) {
  const entries = [
    {"key":"people","label":"택시 이용 관객","value":3000,"unit":"명","min":1,"max":50000,"integer":true,"status":"assumed","confidence":"low","source":"명세 §1.1 · 공연 규모와 이용 의향 추정치, D10 조사 전","owner":"sim","updated":"2026-12-20"},
    {"key":"party_size_p","label":"일행 크기별 비율","value":[0.35,0.4,0.15,0.1],"unit":"share","min":0,"max":1,"integer":false,"status":"assumed","confidence":"low","source":"명세 §1.1 · 1명부터 순서대로, D12 조사 전","owner":"data","updated":"2026-12-20"},
    {"key":"same_gender_p","label":"2인 이상 일행의 동성 비율","value":0.5,"unit":"share","min":0,"max":1,"integer":false,"status":"assumed","confidence":"low","source":"명세 §1.1 · D12 조사 전","owner":"data","updated":"2026-12-20"},
    {"key":"male_p","label":"동성 일행 중 남성 비율","value":0.5,"unit":"share","min":0,"max":1,"integer":false,"status":"assumed","confidence":"low","source":"engine.js makeParties · 단독 탑승 포함","owner":"sim","updated":"2026-12-20"},
    {"key":"optin","label":"합승 동의율","value":0.1764,"unit":"share","min":0,"max":1,"integer":false,"status":"measured","confidence":"medium","source":"NYC TLC HVFHV 2019-10 shared_request_flag · 뉴욕 전체 대리값, D13 설문 전","owner":"data","updated":"2026-12-20"},
    {"key":"decline_p","label":"제안 후 거절 확률","value":0.05,"unit":"share","min":0,"max":1,"integer":false,"status":"assumed","confidence":"low","source":"data.js game.params · D13 설문 전","owner":"sim","updated":"2026-12-20"},
    {"key":"pool_every_s","label":"합승 재조합 주기","value":30,"unit":"s","min":1,"max":3600,"integer":true,"status":"assumed","confidence":"low","source":"명세 §1.2 · 대기 풀 전체를 갱신","owner":"sim","updated":"2026-12-20"},
    {"key":"pool_window_s","label":"기존 합승 탐색 구간","value":120,"unit":"s","min":0,"max":86400,"integer":true,"status":"assumed","confidence":"low","source":"data.js game.params · 호환용으로 보존, 현재 전체 풀 방식은 미사용","owner":"sim","updated":"2026-12-20"},
    {"key":"seats","label":"차량 정원","value":4,"unit":"석","min":1,"max":12,"integer":true,"status":"assumed","confidence":"low","source":"명세 §1.2 · 중형택시 가정","owner":"sim","updated":"2026-12-20"},
    {"key":"detour_min_s","label":"최소 허용 우회 시간","value":300,"unit":"s","min":0,"max":86400,"integer":true,"status":"assumed","confidence":"low","source":"명세 §1.2 · 비율 상한과 비교해 큰 값 적용","owner":"sim","updated":"2026-12-20"},
    {"key":"detour_frac","label":"허용 우회 비율","value":0.1,"unit":"share","min":0,"max":1,"integer":false,"status":"assumed","confidence":"low","source":"명세 §1.2 · 단독 운행 시간 기준","owner":"sim","updated":"2026-12-20"},
    {"key":"pooled_premium","label":"합승 총액 배수","value":1.2,"unit":"배","min":0.1,"max":5,"integer":false,"status":"assumed","confidence":"low","source":"명세 §1.2 · 단독 요금 비례 분할","owner":"sim","updated":"2026-12-20"},
    {"key":"drop_dwell_s","label":"중간 하차 정차 시간","value":60,"unit":"s","min":0,"max":3600,"integer":true,"status":"assumed","confidence":"low","source":"명세 §1.1 · D12 조사 전","owner":"sim","updated":"2026-12-20"},
    {"key":"concourse_s","label":"경기장 내부 이동 시간","value":120,"unit":"s","min":0,"max":7200,"integer":true,"status":"assumed","confidence":"low","source":"data.js game.params · D12 조사 전","owner":"sim","updated":"2026-12-20"},
    {"key":"walk_mps","label":"보행 속도","value":1.2,"unit":"m/s","min":0.1,"max":5,"integer":false,"status":"assumed","confidence":"low","source":"명세 §1.1 · 보행자별 차이 미반영","owner":"sim","updated":"2026-12-20"},
    {"key":"walk_detour","label":"도보 우회 계수","value":1.25,"unit":"배","min":1,"max":5,"integer":false,"status":"assumed","confidence":"low","source":"명세 §1.1 · 직선거리 기준","owner":"sim","updated":"2026-12-20"},
    {"key":"gate_pref","label":"A·B의 승차장 선호 비율","value":[0.6,0.2,0.1,0.1],"unit":"share","min":0,"max":1,"integer":false,"status":"assumed","confidence":"low","source":"명세 §1.1 · A/B/C/D 구역 순서, D12 조사 전","owner":"sim","updated":"2026-12-20"},
    {"key":"walk_limit_s","label":"C의 도보 한도","value":720,"unit":"s","min":0,"max":86400,"integer":true,"status":"assumed","confidence":"low","source":"data.js game.params · 구역 선택 한도","owner":"sim","updated":"2026-12-20"},
    {"key":"board_s","label":"첫 일행 탑승 시간","value":40,"unit":"s","min":1,"max":3600,"integer":true,"status":"assumed","confidence":"low","source":"명세 §1.1 및 engine.js · 첫 일행 기준","owner":"sim","updated":"2026-12-20"},
    {"key":"board_extra_s","label":"추가 일행당 탑승 시간","value":10,"unit":"s","min":0,"max":3600,"integer":true,"status":"assumed","confidence":"low","source":"명세 §1.1 및 engine.js · 두 번째 일행부터","owner":"sim","updated":"2026-12-20"},
    {"key":"zone_slots","label":"구역별 승차 칸","value":[6,4,4,3],"unit":"칸","min":1,"max":500,"integer":true,"status":"assumed","confidence":"low","source":"명세 §1.1 · A/B/C/D 구역 순서, D11 조사 전","owner":"sim","updated":"2026-12-20"},
    {"key":"queue_margin_s","label":"C의 예상 대기 여유 시간","value":20,"unit":"s","min":0,"max":3600,"integer":true,"status":"assumed","confidence":"low","source":"engine.js chooseZoneC · 칸 회전당 추가 추정치","owner":"sim","updated":"2026-12-20"},
    {"key":"taxi_per_min_start","label":"초기 기사 유입","value":4,"unit":"대/분","min":0,"max":240,"integer":false,"status":"assumed","confidence":"low","source":"명세 §1.1 · D7 자료 확보 전","owner":"sim","updated":"2026-12-20"},
    {"key":"taxi_per_min_max","label":"최대 기사 유입","value":20,"unit":"대/분","min":0,"max":240,"integer":false,"status":"assumed","confidence":"low","source":"명세 §1.1 · D7 자료 확보 전","owner":"sim","updated":"2026-12-20"},
    {"key":"taxi_ramp_s","label":"최대 유입 도달 시간","value":900,"unit":"s","min":1,"max":86400,"integer":true,"status":"assumed","confidence":"low","source":"명세 §1.1 · 선형 증가","owner":"sim","updated":"2026-12-20"},
    {"key":"taxi_trials_s","label":"초당 유입 추첨 횟수","value":4,"unit":"회/s","min":1,"max":60,"integer":true,"status":"assumed","confidence":"low","source":"engine.js run · 이항 모형의 시행 횟수","owner":"sim","updated":"2026-12-20"},
    {"key":"return_p","label":"기사 복귀 확률","value":0.5,"unit":"share","min":0,"max":1,"integer":false,"status":"assumed","confidence":"low","source":"명세 §1.1 · 시간·위치 보정 전","owner":"sim","updated":"2026-12-20"},
    {"key":"distance_decay_km","label":"목적지 거리 감쇠 척도","value":15,"unit":"km","min":0.1,"max":500,"integer":false,"status":"assumed","confidence":"low","source":"engine.js makeParties · 인구 가중치의 지수 감쇠","owner":"sim","updated":"2026-12-20"},
    {"key":"extra_min_s","label":"목적지 내부 이동 하한","value":60,"unit":"s","min":0,"max":7200,"integer":true,"status":"assumed","confidence":"low","source":"engine.js makeParties · 균등 분포","owner":"sim","updated":"2026-12-20"},
    {"key":"extra_max_s","label":"목적지 내부 이동 상한","value":420,"unit":"s","min":0,"max":7200,"integer":true,"status":"assumed","confidence":"low","source":"engine.js makeParties · 양 끝 포함","owner":"sim","updated":"2026-12-20"},
    {"key":"extra_mps","label":"목적지 내부 차량 속도","value":7,"unit":"m/s","min":0.1,"max":60,"integer":false,"status":"assumed","confidence":"low","source":"engine.js Router · 추가 요금 거리 추정","owner":"sim","updated":"2026-12-20"},
    {"key":"leg_extra_frac","label":"이전 목적지 내부 이동 반영 비율","value":0.5,"unit":"share","min":0,"max":1,"integer":false,"status":"assumed","confidence":"low","source":"engine.js Router · 다른 구역 연속 하차 시","owner":"sim","updated":"2026-12-20"},
    {"key":"end_hour","label":"공연 종료 시각","value":22,"unit":"시","min":0,"max":23,"integer":true,"status":"assumed","confidence":"low","source":"명세 §1.1 · 서울 현지 시각","owner":"sim","updated":"2026-12-20"},
    {"key":"fare_base_won","label":"기본 요금","value":4800,"unit":"원","min":1,"max":100000,"integer":true,"status":"assumed","confidence":"low","source":"engine.js fare · 프로토타입 요금 가정, D8 확인 전","owner":"sim","updated":"2026-12-20"},
    {"key":"fare_base_m","label":"기본 거리","value":1600,"unit":"m","min":0,"max":100000,"integer":true,"status":"assumed","confidence":"low","source":"engine.js fare · 프로토타입 요금 가정, D8 확인 전","owner":"sim","updated":"2026-12-20"},
    {"key":"fare_step_m","label":"추가 요금 단위 거리","value":131,"unit":"m","min":1,"max":100000,"integer":true,"status":"assumed","confidence":"low","source":"engine.js fare · 프로토타입 요금 가정, D8 확인 전","owner":"sim","updated":"2026-12-20"},
    {"key":"fare_step_won","label":"단위 거리당 요금","value":100,"unit":"원","min":1,"max":10000,"integer":true,"status":"assumed","confidence":"low","source":"engine.js fare · 프로토타입 요금 가정, D8 확인 전","owner":"sim","updated":"2026-12-20"},
    {"key":"fare_round_won","label":"요금 반올림 단위","value":100,"unit":"원","min":1,"max":10000,"integer":true,"status":"assumed","confidence":"low","source":"engine.js fare · 프로토타입 요금 가정, D8 확인 전","owner":"sim","updated":"2026-12-20"},
    {"key":"fare_night_start_h","label":"야간 할증 시작","value":22,"unit":"시","min":0,"max":23,"integer":true,"status":"assumed","confidence":"low","source":"engine.js fare · 프로토타입 요금 가정, D8 확인 전","owner":"sim","updated":"2026-12-20"},
    {"key":"fare_night_peak_h","label":"심야 할증 시작","value":23,"unit":"시","min":0,"max":23,"integer":true,"status":"assumed","confidence":"low","source":"engine.js fare · 프로토타입 요금 가정, D8 확인 전","owner":"sim","updated":"2026-12-20"},
    {"key":"fare_night_end_h","label":"심야 할증 종료","value":2,"unit":"시","min":0,"max":23,"integer":true,"status":"assumed","confidence":"low","source":"engine.js fare · 프로토타입 요금 가정, D8 확인 전","owner":"sim","updated":"2026-12-20"},
    {"key":"fare_night_multiplier","label":"야간 요금 배수","value":1.2,"unit":"배","min":1,"max":5,"integer":false,"status":"assumed","confidence":"low","source":"engine.js fare · 프로토타입 요금 가정, D8 확인 전","owner":"sim","updated":"2026-12-20"},
    {"key":"fare_peak_multiplier","label":"심야 요금 배수","value":1.4,"unit":"배","min":1,"max":5,"integer":false,"status":"assumed","confidence":"low","source":"engine.js fare · 프로토타입 요금 가정, D8 확인 전","owner":"sim","updated":"2026-12-20"},
    {"key":"timeline_s","label":"대기열 기록 주기","value":30,"unit":"s","min":1,"max":3600,"integer":true,"status":"assumed","confidence":"low","source":"engine.js run · 빠른 계산 화면의 기록 해상도","owner":"sim","updated":"2026-12-20"},
    {"key":"max_t_s","label":"탑승 처리 제한 시간","value":21600,"unit":"s","min":1,"max":86400,"integer":true,"status":"assumed","confidence":"low","source":"engine.js run · 도달 시 미탑승 기록","owner":"sim","updated":"2026-12-20"},
    {"key":"traffic_sample_s","label":"교통 표본 간격","value":60,"unit":"s","min":1,"max":3600,"integer":true,"status":"assumed","confidence":"low","source":"명세 §2.4.3 · SUMO 진단 기준","owner":"sim","updated":"2026-12-20"},
    {"key":"traffic_stopped_s","label":"장기 정지 판정 시간","value":300,"unit":"s","min":1,"max":86400,"integer":true,"status":"assumed","confidence":"low","source":"명세 §2.4.3 · SUMO 진단 기준","owner":"sim","updated":"2026-12-20"},
    {"key":"traffic_curb_m","label":"승차장 인근 반경","value":300,"unit":"m","min":1,"max":10000,"integer":false,"status":"assumed","confidence":"low","source":"명세 §2.4.3 · SUMO 진단 기준","owner":"sim","updated":"2026-12-20"},
    {"key":"traffic_gridlock_share","label":"교착 의심 정지 차량 비율","value":0.3,"unit":"share","min":0,"max":1,"integer":false,"status":"assumed","confidence":"low","source":"명세 §2.4.3 · SUMO 예시 기준, 현장 검증 전","owner":"sim","updated":"2026-12-20"}
  ];
  for (const entry of entries) {
    if (Array.isArray(entry.value)) Object.freeze(entry.value);
    Object.freeze(entry);
  }
  const defaults = Object.fromEntries(entries.map(e => [e.key, e.value]));
  root.NmmParams = Object.freeze({
    entries: Object.freeze(entries), defaults: Object.freeze(defaults)
  });
})(globalThis);
