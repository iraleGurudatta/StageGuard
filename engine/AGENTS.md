# Engine

Python AWS scheduling package using boto3. Discovery is restricted to resources tagged `stageguard:managed=true`; schedule evaluation uses explicit timezones, and reconciliation must isolate AWS `ClientError` failures by resource. Use `DemoSimulator` when `STAGEGUARD_DEMO_MODE=true` to run without AWS credentials.

- Lint: `ruff check .`
- Tests: `pytest`
