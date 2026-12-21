# 잠실종합운동장 출입구와 택시 승차장

`access.geojson`은 경도 127.0736°, 위도 37.5159°를 중심으로 반경 2,500m 안의 지점을 담는다. 좌표 순서는 WGS84 경도, 위도다. 구면 거리 계산에 평균 지구 반지름 6,371,008.8m를 썼다. 점의 `properties.distance_m`은 중심에서 잰 직선거리이며 실제 보행거리는 경로에 따라 달라진다.

## 출처와 선택 기준

2026년 12월 21일 수집한 두 원본의 주소와 SHA-256을 `metadata.sources`에 기록했다. `properties.source`와 `source_id`가 각 객체의 원본을 가리킨다.

| 종류 | 개수 | 포함 범위 |
| --- | ---: | --- |
| `gate` | 12 | 운동장 외곽 3곳, 주경기장 2곳, 야구장 7곳 |
| `entrance` | 16 | 종합운동장역 출입구 1~9번과 아시아공원 지하보도 연결 출입구 10~16번 |
| `sidewalk` | 104 | OSM에서 `footway=sidewalk`로 분류한 선 |
| `footway` | 835 | 보행로, 산책로, 계단, 보행을 명시적으로 허용한 자전거도로 등 |
| `crossing` | 651 | 횡단 지점 450개와 횡단 경로 201개. 같은 횡단보도에 여러 객체가 있을 수 있다. |
| `taxi` | 14 | 서울시 TOPIS 택시승차대 중 사용 여부가 Y인 지점 |

**보행 시설**은 [© OpenStreetMap contributors](https://www.openstreetmap.org/copyright)의 [Overpass 원본](https://overpass-api.de/api/map?bbox=127.0441,37.4929,127.1031,37.5389)을 가공했다. OSM 파생 자료에는 [ODbL 1.0](https://opendatacommons.org/licenses/odbl/1-0/)이 적용된다. 주변 학교와 아파트의 문을 섞지 않도록 검토한 운동장 노드 ID만 남겼다. 예를 들어 [남문](https://www.openstreetmap.org/node/3975338449)과 [동문](https://www.openstreetmap.org/node/14158992682)은 [서울시 체육시설관리사업소 안내](https://stadium.seoul.go.kr/about/location)에도 나온다. 출입구마다 현장 개방 여부를 조사하지 않았고 [주경기장 공사](https://stadium.seoul.go.kr/reserve/jamsil/mainstadium)와 행사에 따라 통행이 제한될 수 있다.

보행 가능 여부는 지도 태그를 기준으로 분류했다. 면으로 표시된 광장, 출입이 제한된 길과 보행 허용 표시가 없는 자전거도로는 제외했다. 반경 안에 연속으로 들어오는 원본 꼭짓점이 두 개 이상인 선만 사용한다. 반경을 벗어났다가 들어오는 선은 분리해 두 번째부터 ID에 `#2` 등을 붙인다. 이 때문에 경계 부근의 일부 구간이 짧아진다. 자료에 경로가 없더라도 시설 유무를 단정할 수 없다.

**택시 승차장**은 [서울특별시 TOPIS 택시승차대정보 조회](https://topis.seoul.go.kr/map/openTaxiMap.do)의 [목록](https://topis.seoul.go.kr/map/taxiMap/selectTaxiStopList.do) 331행에서 `layerGubn=TAXI`, `useYn=Y`를 만족하는 항목을 골랐다. 위치 변경 전 좌표가 기록될 수 있는 `orgXcrd`, `orgYcrd`는 제외하고 `xcrd`, `ycrd`를 사용했다. 잠실실내수영장 3주차장 앞(S-16)은 사용 여부가 N이라 제외했다. 임의 승차 지점은 추가하지 않았다. 목록은 현장 영업 상태, 정차 가능 대수나 행사 당일 운영을 보장하지 않는다.

## SUMO 연결

```python
import sumolib
from jamsil.access import gates

net = sumolib.net.readNet("reports/jamsil/network.net.xml", withPedestrianConnections=True)
origins, stops = gates(net)
```

`gates(net)`는 가장 가까운 공식 승차장 두 곳을 올림픽로에서 보행과 택시를 모두 허용하는 길이 30m 이상의 엣지에 연결한다. 사용 방향은 모형에서 지정한다. 서울시 원본 좌표는 유지하고 정차 지점은 가장 오른쪽의 택시 허용 차로 중심선에 투영한다. `pos`는 차로 시작점에서 잰 중심 위치이며 양끝에 15m씩 확보한다. 30m 구간은 시뮬레이션용 길이로 현장 실측값과 구별한다.

| TOPIS ID | 명칭 | 경도 | 위도 | 모형 방향 |
| --- | --- | ---: | ---: | --- |
| S-17 | 잠실 학생체육관 입구 | 127.07656 | 37.51179 | 서행 |
| S-50 | 잠실종합운동장역 1번출구 | 127.07472 | 37.51092 | 동행 |

출발점은 운동장 외곽과 주경기장 문 중 두 승차장 모두와 보행 연결이 있는 곳을 고른다. 올림픽로 본선과 내부 교차로 엣지는 출발점에서 제외한다. 출발점과 승차장 모두 원본 좌표에서 30m 안에 연결 가능한 위치가 있어야 한다. 반환값의 `distance_m`은 지도 원본에서 SUMO 차로 또는 보행 경로까지의 위치 차이다. 보행 연결 판정은 SUMO에서 표현한 네트워크 기준이며 개별 통행 경로나 현장 통제 여부는 별도로 확인해야 한다.

## 재현

표준 라이브러리만으로 추출할 수 있다. 프로젝트 루트에서 두 원본을 내려받은 뒤 실행한다. 공개 목록과 지도는 수시로 변경되므로 재수집한 자료의 해시와 개수가 달라질 수 있다.

```sh
mkdir -p reports/jamsil
curl -fsSL 'https://overpass-api.de/api/map?bbox=127.0441,37.4929,127.1031,37.5389' -o reports/jamsil/from-overpass.osm
curl -fsSL 'https://topis.seoul.go.kr/map/taxiMap/selectTaxiStopList.do' -o reports/jamsil/topis.json
python3 -m jamsil.access.extract --topis reports/jamsil/topis.json
python3 -m unittest jamsil.access.test_extract jamsil.access.test_gates
```

보관된 원본을 쓰면 `--retrieved YYYY-MM-DD`로 실제 수집일을 지정한다. 묶음 도로망의 `roads.osm.gz`에는 보행 경로에 연결되지 않은 출입구 노드가 생략되어 있어 추출에는 전체 지도 XML이 필요하다.
