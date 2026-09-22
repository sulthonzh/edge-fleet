.PHONY: build up down logs ps test-unit e2e fleet rollout demo clean

build:
	docker compose build

up:
	docker compose up -d --build

down:
	docker compose down

logs:
	docker compose logs -f --tail=50

ps:
	docker compose ps

test-unit:
	scripts/test-unit.sh all

# Fleet snapshot via the ingest API (works on any docker daemon, local or remote)
fleet:
	docker compose exec ingest python -c "import urllib.request,json; print(json.dumps(json.load(urllib.request.urlopen('http://127.0.0.1:8080/api/fleet')), indent=2))"

rollout:
	docker compose --profile tools run --rm ops run --api http://ingest:8080 --broker broker:1883 --target-version ${VERSION:-2.1.0} --ack-timeout ${ACK_TIMEOUT:-30}

e2e:
	scripts/e2e-verify.sh

demo:
	scripts/demo.sh

clean:
	docker compose down -v --remove-orphans
