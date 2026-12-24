.PHONY: check serve experiment baseline reproduce sumo-setup sumo-batch sumo-ablation sumo-replay sumo-presets sumo-example sumo-check sumo

# Use a project-local SUMO, including from a directory whose name contains spaces.
SUMO_ENV = PATH="$(CURDIR)/.venv/bin:$$PATH"

check:
	node scripts/build-registry.mjs --check
	node scripts/check-traffic.mjs --check
	node --test tests/*.test.mjs
	$(MAKE) sumo-check

serve:
	$(SUMO_ENV) python3 -m micro.web

experiment:
	node scripts/experiment.mjs

baseline:
	node scripts/build-registry.mjs
	node scripts/check-traffic.mjs
	node scripts/experiment.mjs --out reports/baseline
	cp reports/baseline/study.json lab/baseline.json

reproduce:
	node scripts/experiment.mjs --workers 2 --out reports/reproduction
	cmp lab/baseline.json reports/reproduction/study.json

sumo-setup:
	python3 -m venv .venv
	.venv/bin/python -m pip install -r micro/requirements.txt

sumo-example:
	$(SUMO_ENV) python3 -m micro.run

sumo-batch:
	$(SUMO_ENV) python3 -m micro.batch

sumo-ablation:
	$(SUMO_ENV) python3 -m micro.ablation

sumo-replay:
	$(SUMO_ENV) python3 -m micro.replay
	node scripts/check-street.mjs --write

sumo-presets:
	$(SUMO_ENV) python3 -m micro.presets

sumo-check:
	python3 seoul/calibrate.py --check
	python3 pedestrian/build_profile.py --check
	python3 -m unittest seoul.test_calibrate pedestrian.test_profile
	python3 -m unittest discover -s micro -t .
	node scripts/check-street.mjs

sumo: sumo-batch sumo-replay sumo-ablation

.PHONY: jamsil-network jamsil-replay jamsil-unit jamsil-traffic-unit jamsil-volume-unit
jamsil-network:
	$(SUMO_ENV) python3 -m jamsil.network
	$(SUMO_ENV) python3 -m jamsil.atlas

jamsil-replay:
	$(SUMO_ENV) python3 -m jamsil.service

jamsil-traffic-unit:
	$(SUMO_ENV) python3 -B -m unittest jamsil.test_activity jamsil.test_circulation jamsil.test_coverage jamsil.test_taxi_routes jamsil.test_turn_clearance
	node --test tests/jamsil_traffic.test.mjs

jamsil-volume-unit:
	$(SUMO_ENV) python3 -B -m unittest seoul.test_evening jamsil.test_volume
	node --test tests/jamsil_volume.test.mjs

jamsil-unit: jamsil-traffic-unit jamsil-volume-unit
	$(SUMO_ENV) python3 -m unittest seoul.test_jamsil jamsil.test_network jamsil.test_restrictions jamsil.test_junction jamsil.test_flows jamsil.test_atlas jamsil.test_service jamsil.test_web jamsil.access.test_gates jamsil.access.test_extract jamsil.land.test_land jamsil.official.test_official
	node --test tests/jamsil.test.mjs

.PHONY: moata30-prepare moata30-run moata30-unit

moata30-prepare:
	bash moata30/start.command --generate-only --export-web

moata30-run:
	bash moata30/start.command

moata30-unit:
	bash moata30/start.command --setup-only
	python3 -B moata30/test_setup.py
	node --test tests/moata30.test.mjs

.PHONY: moata30-live moata30-live-prepare moata30-live-resume moata30-live-unit

# ARGS="--until 2400" stops the same scenario early. RUN selects an existing run folder.
moata30-live:
	bash moata30/start.command --setup-only
	moata30/.venv/bin/python -B -m moata30.live $(ARGS)

moata30-live-prepare:
	bash moata30/start.command --setup-only
	moata30/.venv/bin/python -B -m moata30.live --prepare-only $(ARGS)

moata30-live-resume:
	@test -n "$(RUN)" || { echo "RUN=moata30/runs/<실행 폴더>를 지정하세요."; exit 2; }
	moata30/.venv/bin/python -B -m moata30.live --resume "$(RUN)" $(ARGS)

moata30-live-unit:
	moata30/.venv/bin/python -B -m unittest moata30.test_live_dispatch moata30.test_live_fleet moata30.test_live_session
