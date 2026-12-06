from unittest.mock import MagicMock, patch

import yaml
from click.testing import CliRunner

from algotrading_platform.cli.algoplat import cli


def test_live_submit_posts_yaml(tmp_path):
    cfg_path = tmp_path / "live.yaml"
    cfg_path.write_text(
        yaml.safe_dump(
            {
                "strategy": {"name": "x.X", "s3_source": "s3://b/k.py", "class": "X"},
                "ml": {"enabled": False},
                "params": {},
                "data": {
                    "symbol": "EUR/USD",
                    "timeframes": ["M5"],
                    "start": "2024-01-01",
                    "end": "2024-02-01",
                },
                "venue": {"leverage": 30, "starting_balance": 10000},
                "live": {"duration_hours": 1},
            }
        )
    )

    fake = MagicMock()
    fake.__enter__.return_value = fake
    fake.__exit__.return_value = None
    fake.post.return_value = MagicMock(
        status_code=201, json=lambda: {"run_id": "abc-uuid"}
    )

    with patch("httpx.Client", return_value=fake):
        runner = CliRunner()
        result = runner.invoke(
            cli,
            [
                "live",
                "submit",
                "--config",
                str(cfg_path),
                "--hours",
                "1",
                "--server",
                "http://cp:8080",
                "--token",
                "tok",
            ],
        )
    assert result.exit_code == 0, result.output
    assert "abc-uuid" in result.output


def test_live_list_prints_runs():
    fake = MagicMock()
    fake.__enter__.return_value = fake
    fake.__exit__.return_value = None
    fake.get.return_value = MagicMock(
        status_code=200,
        json=lambda: [
            {
                "run_id": "u-1",
                "status": "running",
                "strategy_name": "rsi",
                "symbol": "EURUSD",
                "started_at": "2026-05-24T00:00:00Z",
                "ended_at": None,
            }
        ],
    )
    with patch("httpx.Client", return_value=fake):
        runner = CliRunner()
        result = runner.invoke(
            cli,
            ["live", "list", "--server", "http://cp:8080", "--token", "tok"],
        )
    assert result.exit_code == 0
    assert "rsi" in result.output
