import time
from src.agents.integration_agent import IntegrationAgent

files = {f"src/f{i}.py": "def f():\n    return 1\n" * 40 for i in range(8)}
agent = IntegrationAgent()

t = time.time()
report = agent.inspect_artifacts(files, run_id="local_test")
print("sure:", round(time.time() - t, 1), "sn")
print("review_mode:", report.review_mode, "| fallback_reason:", report.fallback_reason)
print(report.summary)
