# SUMO 재생 기록 · NMMREC/1

[SUMO 3D](../sumo3d.html)에서 **기록 저장**을 누르면 현재 시나리오 한 개를 `.nmmrec`로 받는다. **기록 열기**로 파일을 선택하면 해당 시나리오와 시드로 처음부터 재생한다. 변환과 확인은 브라우저 안에서 이루어진다. HTTPS 또는 로컬 서버에서 Web Crypto와 압축 스트림을 지원하는 브라우저를 사용한다. 기초 지도와 렌더링 라이브러리를 가져올 때는 네트워크 연결이 필요하다.

터미널에서는 저장소 루트에서 Node.js 22 이상으로 실행한다. 출력 파일이 있으면 덮어쓰지 않는다.

```sh
node scripts/convert-recording.mjs C_nyc /tmp/C_nyc.nmmrec
node --test tests/recording.test.mjs
```

## 범위

현재 지원 대상은 이 저장소의 시드 7 기록 `A`, `B_nyc`, `C_nyc`, `B_60`이다. `C_60`은 교착으로 제외되어 재생 데이터가 없다. 합승 조건은 시나리오 이름을 따른다. `_nyc`의 동의율은 17.64%, `_60`은 60%이며 A에서는 합승을 하지 않는다. 파일 내 `map.params`는 네 시나리오에서 공유하는 기본값이다.

이 버전은 명세 4.3절 중 기존 SUMO 기록을 옮기는 데 필요한 부분을 구현했다. 실제 기록의 불규칙한 샘플 간격과 일행 단위 정보를 유지한다. 차량의 10 Hz 상태, 보행자의 5 Hz 좌표, 고도, 방향지시등, 결제 이벤트는 원본에 없다. 웹 뷰어에 보이는 보행 경로와 하차 후 위치는 기존 시각화의 추정치다. zstd, UTM 52N 변환, UE 수신기는 구현 범위에 포함하지 않았다.

## 파일 구조

| 순서 | 내용 |
| --- | --- |
| 1 | ASCII `NMMREC/1\n` 9바이트 |
| 2 | 이어지는 JSON의 바이트 수를 담은 32비트 부호 없는 정수, 리틀 엔디언 |
| 3 | UTF-8 JSON `{header, sizes}`. `sizes`는 압축된 각 블록의 바이트 수다. |
| 4 | 각자 독립적으로 gzip 압축된 UTF-8 JSON 블록. 0번은 지도·운행 정보, 1번부터는 60초 단위로 분리한 차량 궤적이다. |

`header`에는 프로필 이름, 시나리오, 시드, 좌표계, 도로 형상 해시, ID 범위, 구간 길이, 압축 방식, 각 블록의 압축 전 SHA-256이 들어간다. `roadSHA256`은 `JSON.stringify(map.edges)`의 UTF-8 바이트 기준이다.

- `map.edges`의 각 항목은 `[도로 길이(m), [[경도, 위도], …]]`이며 좌표는 EPSG:4326이다. `map.stadium`은 원본의 위도·경도 순서를 따른다.
- `run`은 원본의 지표, 30초 간격 대기열, 도보 시간, 택시 운행 정보, 일행 정보를 담는다. 택시 ID는 0부터 `ids.taxis - 1`까지다. 일반 차량은 `ids.taxis`부터 원본 `bg` 배열 순서대로 번호를 매긴다. 일행 ID는 원본 `parties` 배열의 인덱스다.
- `events`의 각 항목은 `[공연 종료 후 초, 종류, 일행 ID, 택시 ID 또는 null, 구역 또는 목적지 인덱스]`다. 호출 `request`, 승차장 도착 `at_zone`, 탑승 `board`, 하차 `drop`이 시각순으로 들어간다. 목적지 인덱스는 하차에만 쓰인다. 집 도착은 기존 뷰어처럼 하차 시각과 일행별 추가 시간의 합이다.
- 각 궤적 블록은 `{start, rows}`다. 각 행은 `[차량 ID, t, edge, pos, Δt, Δedge, Δpos, …]`이며 시간은 초, 위치는 도로 시작점에서의 거리(0.1m 단위 정수)다. 구간 경계를 가로지르는 차량은 보간에 필요한 원본 관측점을 양쪽에 하나씩 더 둔다. 이어 붙일 때는 `start ≤ t < start + 60`인 점만 취한다.

## 읽기와 검증

```js
import { openRecording, readRecording } from "./recording/codec.mjs";

const index = await openRecording(file); // file은 File 또는 Blob
const { rows } = await index.minute(5);  // 300초부터 360초 직전까지의 블록
const { header, map, run, events } = await readRecording(file);
```

`openRecording`은 머리 정보와 오프셋을 읽고, 요청한 구간을 해제해 해시를 검사한다. 웹 뷰어는 `readRecording`으로 전체 궤적을 복원한 뒤 기존 재생 함수를 사용한다. 입력 제한은 파일당 16 MiB, 머리 정보 64 KiB, 압축 해제한 블록당 4 MiB다.

뷰어는 `fingerprints.mjs`에 등록한 머리 정보의 SHA-256과 현재 도로·비교 데이터가 일치하는 파일만 연다. 덕분에 임의 파일의 수치가 기존 비교표에 섞이지 않는다. 원본 또는 포맷을 의도적으로 교체할 때는 다음 명령으로 새 값을 출력하고 변경 내용을 검토한 뒤 `recording/fingerprints.mjs`에 반영한다.

```sh
node scripts/convert-recording.mjs --fingerprints
```
