"""Wait for the exact upload to appear in this run before starting Pages."""
import json
import os
import subprocess
import time
from urllib.parse import urlencode


# Upload finalization may precede artifact discovery. Allow two seconds for
# propagation even if the REST list becomes consistent before the Pages client.
DELAYS = (2, 2, 4, 8, 16)


def wait_for_artifact(repository, run_id, name, artifact_id):
    if not name or run_id <= 0 or artifact_id <= 0:
        raise ValueError("Missing Pages artifact name, run ID or upload ID")
    endpoint = (f"repos/{repository}/actions/runs/{run_id}/artifacts?"
                + urlencode({"name": name}))
    for attempt, delay in enumerate(DELAYS, 1):
        time.sleep(delay)
        try:
            result = json.loads(subprocess.check_output(
                ["gh", "api", endpoint], timeout=10))
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as error:
            reason = f"artifact lookup failed ({error})"
        else:
            # deploy-pages selects by name, so a second match is unsafe.
            matches = [item for item in result["artifacts"] if item["name"] == name]
            if len(matches) > 1 or result["total_count"] > 1:
                raise RuntimeError(f"Ambiguous Pages artifact {name} for run {run_id}")
            reason = "not listed yet"
            if matches:
                item = matches[0]
                if item["id"] != artifact_id or item["workflow_run"]["id"] != run_id:
                    raise RuntimeError(f"Wrong Pages artifact for run {run_id}, expected ID {artifact_id}")
                if item["expired"]:
                    raise RuntimeError(f"Pages artifact {artifact_id} has expired")
                if item["size_in_bytes"] > 0:
                    print(f"Pages artifact {name} (ID {artifact_id}) ready on attempt {attempt}")
                    return
                reason = "size not available yet"
        print(f"Pages artifact {name} (ID {artifact_id}), check {attempt}/{len(DELAYS)}: "
              f"{reason}", flush=True)
    raise RuntimeError(f"Pages artifact {artifact_id} unavailable after {len(DELAYS)} checks. "
                       "Deployment skipped. Rebuild from dashboard-data to retry.")


if __name__ == "__main__":
    wait_for_artifact(os.environ["GITHUB_REPOSITORY"], int(os.environ["GITHUB_RUN_ID"]),
                      os.environ["PAGES_ARTIFACT_NAME"], int(os.environ["PAGES_ARTIFACT_ID"]))
