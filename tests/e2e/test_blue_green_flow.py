"""
End-to-End lifecycle tests for Zero-Downtime Blue-Green Promotion & Auto-Rollback.
"""

import os
import sys

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

from app.app import create_app
from dashboard.api.engine import ReleaseEngine
from dashboard.app import create_dashboard_app, create_router_app


def test_full_canary_cutover_fault_and_auto_rollback_e2e(tmp_path):
    blue_app = create_app(env_name="blue", version_str="1.0.0", git_commit="blue100", port=8001)
    green_app = create_app(env_name="green", version_str="2.0.0", git_commit="green200", port=8002)

    engine = ReleaseEngine(
        base_dir=str(tmp_path),
        infra_dir=ROOT_DIR,
        db_path=str(tmp_path / "e2e.db"),
        vault_db_path=str(tmp_path / "vault.db"),
        vault_key_path=str(tmp_path / "vault.key"),
        blue_client=blue_app.test_client(),
        green_client=green_app.test_client(),
    )
    dash = create_dashboard_app(engine).test_client()
    router = create_router_app(engine).test_client()

    # 1. Confirm initial traffic hits BLUE v1.0.0
    ver0 = router.get("/version")
    assert ver0.status_code == 200
    assert ver0.get_json()["environment"] == "blue"
    assert ver0.get_json()["version"] == "1.0.0"

    # 2. Stage v2.5.0 onto GREEN with Smoke Gate + Canary 25%
    deploy = dash.post(
        "/api/deploy",
        json={"target": "green", "version": "2.5.0", "git_commit": "e2e250", "canary_pct": 25, "auto_promote": False},
    )
    assert deploy.status_code == 200
    djson = deploy.get_json()
    assert djson["version"] == "2.5.0"
    assert djson["smoke"]["passed"] is True
    assert djson["traffic"]["green_weight"] == 25

    # 3. Full cutover 100% to GREEN
    cut = dash.post("/api/split", json={"blue_weight": 0, "reason": "E2E full green promotion"})
    assert cut.status_code == 200
    ver1 = router.get("/version")
    assert ver1.get_json()["environment"] == "green"
    assert ver1.get_json()["version"] == "2.5.0"

    # 4. Simulate production failure on GREEN -> Auto circuit breaker rolls back to BLUE
    fail = dash.post("/api/fault", json={"target": "green", "action": "fail"})
    assert fail.status_code == 200

    assert engine.evaluate_watchdog_tick() is None  # 1st unhealthy probe
    rollback_ev = engine.evaluate_watchdog_tick()  # 2nd consecutive -> trip circuit breaker
    assert rollback_ev is not None
    assert rollback_ev["event_type"] == "AUTO_ROLLBACK"
    assert rollback_ev["target"] == "blue"

    # 5. Confirm live router is serving healthy BLUE v1.0.0 with zero downtime
    ver2 = router.get("/version")
    assert ver2.status_code == 200
    assert ver2.get_json()["environment"] == "blue"
    assert ver2.get_json()["version"] == "1.0.0"

    history = dash.get("/api/history").get_json()["events"]
    event_types = [e["event_type"] for e in history]
    assert "AUTO_ROLLBACK" in event_types
    assert "CUTOVER_GREEN" in event_types
