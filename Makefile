# Convenience targets. On Windows use WSL/Git Bash, or run the commands inside by hand.
.PHONY: up down logs reset bootstrap smoke test test-gateway test-evals eval eval-broken failover cache overhead

up:            ## build and start the whole stack
	docker compose up --build -d

down:
	docker compose down

reset:         ## wipe all data (database volume) and restart clean
	docker compose down -v

logs:
	docker compose logs -f gateway

bootstrap:     ## create demo tenants/keys and publish prompts
	python scripts/bootstrap_demo.py

smoke:         ## end-to-end checks against the running stack
	python scripts/smoke_test.py

test: test-gateway test-evals

test-gateway:
	cd gateway && python -m pytest -q

test-evals:
	cd evals && python -m pytest -q

eval:          ## run the golden-set gate against the mock model (start `uvicorn app:app --port 9000` in mock-llm first, or use compose port 9001 via EVAL_BASE_URL)
	gatekeeper-evals run

eval-broken:   ## show the gate blocking three deliberately broken prompts
	-gatekeeper-evals run --suite ticket-classifier --prompt-file evals/examples/ticket-classifier.no-json.yaml
	-gatekeeper-evals run --suite ticket-classifier --prompt-file evals/examples/ticket-classifier.label-drift.yaml
	-gatekeeper-evals run --suite article-summarizer --prompt-file evals/examples/article-summarizer.hallucinating.yaml

failover:
	python scripts/failover_drill.py

cache:
	python scripts/cache_benchmark.py

overhead:
	python scripts/overhead_benchmark.py
