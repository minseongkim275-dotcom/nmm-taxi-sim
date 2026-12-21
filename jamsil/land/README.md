# 잠실 지도 배경

[© OpenStreetMap contributors](https://www.openstreetmap.org/copyright) 자료를 [ODbL 1.0](https://opendatacommons.org/licenses/odbl/1-0/)에 따라 가공했다. `land.geojson.gz`는 2026년 12월 21일 [잠실 일대 지도](https://overpass-api.de/api/map?bbox=127.0441,37.4929,127.1031,37.5389)의 WGS84 경도·위도 다각형 모음이다. `metadata.sources`에 원본 URL과 SHA-256을, 각 `source_id`에 OSM 객체 종류와 번호를 기록했다.

| 종류 | 다각형 수 | 범위 |
| --- | ---: | --- |
| park | 224 | 공원, 정원, 숲, 초지 |
| water | 23 | 한강, 탄천, 석촌호수 등 수면 |
| pitch | 201 | 운동장, 트랙, 놀이시설 등 |
| building | 10,208 | 일반 건물, 체육시설 건물 등 |
| stadium | 6 | 주경기장, 잠실야구장, 체육관 등 |

경계에서 잘린 [한강 서쪽](https://www.openstreetmap.org/relation/152336), [한강 동쪽](https://www.openstreetmap.org/relation/3769500), [탄천](https://www.openstreetmap.org/relation/9035438), 녹지와 대학 건물은 관계 전체 자료를 추가로 받았다. 동일한 노드 ID로 이어지는 원본 선을 연결하고 내부 고리를 뺀 다음 지도 범위에 맞게 잘랐다. 하천 중심선에서 폭을 추정하지 않았다. [석촌호수](https://www.openstreetmap.org/relation/9856886)처럼 경계를 걸친 다각형은 잘린 뒤 여러 조각이 될 수 있다. 주경기장은 바깥쪽 시설 경계와 중복되지 않도록 [내부가 뚫린 건물 경계](https://www.openstreetmap.org/relation/20348235)를 사용했다.

`from jamsil.land import polygons`의 `polygons(net)`는 SUMO 평면 좌표로 투영한 뒤 0.1m 단위로 반올림한다. `points`는 닫힌 외곽선이고 `holes`가 있으면 각 내부 고리도 같은 경로에 추가해 `fill("evenodd")`로 그린다. 배경의 도형은 차량과 보행자 통행 가능 여부를 판정하는 데 사용하지 않는다.

## 재추출

배포 자료를 읽고 단위 테스트를 실행할 때는 Python 표준 라이브러리만 사용한다. 원본에서 다시 추출할 때만 Shapely가 필요하다. 아래 명령은 프로젝트 루트에서 실행한다.

```sh
python3 -m unittest jamsil.land.test_land
mkdir -p reports/jamsil
curl -fsSL 'https://overpass-api.de/api/map?bbox=127.0441,37.4929,127.1031,37.5389' -o reports/jamsil/from-overpass.osm
curl -fsSL 'https://api.openstreetmap.org/api/0.6/relation/{152336,3769500,9035438,14729555,16467729}/full' -o 'reports/jamsil/#1.osm'
python3 -m venv reports/jamsil/land-env
reports/jamsil/land-env/bin/python -m pip install shapely==2.0.7 numpy==1.26.4
reports/jamsil/land-env/bin/python -m jamsil.land.extract
```

공개 지도는 갱신된다. 새로 받은 지도와 관계의 버전이 다르면 추출을 중단한다. 지도 범위에서 새로운 복합 다각형이 누락되면 `metadata.incomplete_relations`를 확인한다.
