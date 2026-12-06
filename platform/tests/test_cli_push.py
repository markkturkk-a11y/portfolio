from unittest.mock import MagicMock, patch

from click.testing import CliRunner

from algotrading_platform.cli.algoplat import cli


def test_strategy_push_uploads_to_s3(tmp_path):
    f = tmp_path / "strat.py"
    f.write_text("class Foo: pass\n")

    with patch("algotrading_platform.persistence.s3.S3Client") as Cli:
        instance = MagicMock()
        Cli.return_value = instance
        runner = CliRunner()
        result = runner.invoke(
            cli,
            ["strategy", "push", "--file", str(f), "--name", "rsi/v1.2"],
        )
    assert result.exit_code == 0, result.output
    assert instance.upload_file.called
    args, kwargs = instance.upload_file.call_args
    assert "s3://algotrading-platform/strategies/rsi/v1.2.py" == args[1]
    assert "s3://algotrading-platform/strategies/rsi/v1.2.py" in result.output


def test_ml_push_uploads(tmp_path):
    f = tmp_path / "w.pt"
    f.write_bytes(b"\x00\x01\x02")

    with patch("algotrading_platform.persistence.s3.S3Client") as Cli:
        instance = MagicMock()
        Cli.return_value = instance
        runner = CliRunner()
        result = runner.invoke(
            cli,
            ["ml", "push", "--file", str(f), "--name", "chronos/v1"],
        )
    assert result.exit_code == 0, result.output
    args, _ = instance.upload_file.call_args
    assert args[1] == "s3://algotrading-platform/ml-models/chronos/v1.pt"
    assert "s3://algotrading-platform/ml-models/chronos/v1.pt" in result.output
