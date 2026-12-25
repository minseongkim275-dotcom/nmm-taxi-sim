# 공연 종료 뒤 택시 수요·교통 학습 자료 생성기

SUMO 5km 잠실 도로망에서 공연 종료 30분 전부터 90분 뒤까지 돌리고, E가 쓸 1분 입력과 5·10분 뒤 정답을 만든다. 기존 `concert`, `live` 실행은 읽기만 하고 결과는 `moata30/runs/forecast_lab/`에만 쓴다. E의 학습 모델은 들어 있지 않다.

수요, 승객·기사 행동, 택시 공급은 가정값이다. 배경 교통은 TOPIS 평균에 배율을 곱한 합성값이다. 현장 실측이 아니다. 값별 출처는 `config.py`의 `measured / derived / assumed / stress` 표지를 본다.

## 준비

Python 3.9와 `moata30/requirements*.txt`의 SUMO 1.27.0 환경이 필요하다. 도로망 `moata30/map/concert5-forks/d13c2a20e990b0f2/jamsil-live.net.xml.gz`는 해시가 다르면 시작하지 않는다.

## 실행

저장소 루트에서 실행한다.

```bash
PY="moata30/.venv/bin/python -B -m moata30.forecast_lab.batch"
$PY calibrate                 # 평시 통과 초. 처음 한 번
$PY plan smoke                # 계획만 만든다
$PY run smoke --workers 2     # 끊기면 같은 명령으로 이어서 한다
$PY status smoke
$PY estimate smoke            # 측정한 시간·용량과 480/768/1056회 추정
$PY congest smoke             # 진입로마다 평시·정체·회복이 나왔는지
$PY release smoke             # E에게 줄 폴더
$PY plan policy && $PY run policy && $PY compare policy
```

준비된 묶음은 `smoke`(5회), `policy`(P0·P1·P2 짝비교, 시드 10개로 30회), `scale`(배율 6개를 같은 시드 4개로 24회), `pilot48`, `first480`이다. 48회를 넘는 묶음은 `--allow-large` 없이는 돌지 않는다. 직접 쓴 계획은 `plan 이름 --spec 계획.json`으로 넣는다.

## 테스트

```bash
moata30/.venv/bin/python -B -m unittest discover -s moata30 -t . -p 'test_forecast_*.py'
```

`test_forecast_map.py`는 실제 도로망을 읽어 1분 넘게 걸린다. 나머지는 SUMO 없이 돈다.

## 모듈

| 파일 | 역할 |
|---|---|
| `config.py`, `world.py`, `behavior.py` | 시나리오 설정, 관객·일행·택시·배경차 생성, 정책과 무관한 행동 난수 |
| `registry.py`, `mapping.py` | 승차대·칸·진입로 등록표. 호출이나 미래 교통을 받지 않는 고정 경로 비용 |
| `session.py`, `run.py` | SUMO 연결과 주행 한 번 |
| `control.py`, `policies.py`, `adapters.py` | 제안·확보·배정·탑승 제어, 정책 P0~P3, A·B·C·E와 견적의 모의 어댑터 |
| `ledger.py`, `detectors.py` | 사건 원장, 진입로 양단의 차량별 통과 시각 |
| `minutes.py`, `targets.py`, `quality.py`, `dataset.py` | 1분 집계, 정답, 당시 알던 값과 정답 품질 판정, 표 |
| `collisions.py`, `congestion.py` | 충돌이 가리는 정답, 진입로 혼잡 판정. 값의 근거는 [근거 문서](../../docs/forecast-lab-evidence.md) |
| `contract.py`, `baseline.py`, `exchange.py`, `replay.py`, `evaluate.py`, `offline.py` | `be-forecast.v0.1` 검사, 01 기준선, 예측 캐시, SUMO 없는 재생과 채점 |
| `split.py`, `batch.py` | 가족 단위 분할, 누출 검사, 반복·재시도·릴리스 |
| `regression.py` | 기존 시드 11 실행을 복사해 다시 돌리고 비교. 로컬 `runs/concert5` 기록이 필요하다 |

## E가 쓰는 법

릴리스 폴더의 `README.md`를 본다. 표준 라이브러리만 있으면 된다. `predict(current, history, roads, as_of)` 함수 하나를 만들어 `--model 모듈:함수`로 넣는다. 빈칸은 미상이고 0이 아니다.
