.PHONY: certs keys build up down logs ps test-unit e2e chaos fleet rollout demo ui build-arm clean

certs:
	bash scripts/gen-certs.sh

keys:
	bash scripts/gen-manifest-keys.sh

build: certs keys
	docker compose build

up: certs keys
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
	docker compose --profile tools run --rm --build ops run --api http://ingest:8080 --broker broker:8883 --target-version ${VERSION:-2.1.0} --ack-timeout ${ACK_TIMEOUT:-30}

ui:
	docker compose --profile ui up -d portainer
	@echo "Portainer CE: https://localhost:$$(docker compose port portainer 9443 2>/dev/null || echo 19443)"

# ARM64 build of the gateway image (edge devices are often ARM).
# One-time prerequisite for amd64 build hosts:
#   docker run --privileged --rm tonistiigi/binfmt --install arm64
build-arm:
	docker buildx build --platform linux/arm64 -t edge-fleet-gateway:arm64 services/gateway

chaos:
	scripts/chaos.sh

e2e:
	scripts/e2e-verify.sh

demo:
	scripts/demo.sh

clean:
	docker compose down -v --remove-orphans
