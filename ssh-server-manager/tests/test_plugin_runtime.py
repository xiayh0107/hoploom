from __future__ import annotations

import json
import struct
import zlib

import pytest

from ssh_server_manager import audit, cli
from ssh_server_manager.application import ApplicationServices
from ssh_server_manager.db import Database
from ssh_server_manager.plugin_runtime import run_declarative_transform


class _FakeRunner:
    def __init__(self, responses: dict[tuple[str, ...], dict]):
        self.responses = responses
        self.calls: list[tuple[str, list[str]]] = []

    def execute(self, identifier: str, command: list[str], **kwargs):
        self.calls.append((identifier, list(command)))
        key = tuple(command)
        if key in self.responses:
            return self.responses[key]
        return {"ok": True, "returncode": 0, "stdout": "", "stderr": "", "latency_ms": 5}


def _tiny_png(width: int = 2, height: int = 3) -> bytes:
    def chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    raw = b"".join(b"\x00" + b"\xff\x00\x00" * width for _ in range(height))
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b"")


def test_builtin_gpu_docker_slurm_and_systemd_declarative_plugins(tmp_path, monkeypatch):
    monkeypatch.setenv("SSM_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("SSM_RUNTIME_DIR", str(tmp_path / "run"))
    db = Database(tmp_path / "manager.db")
    host = db.create_server(alias="gpu01", hostname="10.0.0.2", username="ml", tags=["gpu", "slurm", "docker"])

    gpu_argv = (
        "nvidia-smi",
        "--query-gpu=index,name,utilization.gpu,memory.used,memory.total,temperature.gpu,power.draw",
        "--format=csv,noheader",
    )
    slurm_argv = ("squeue", "--format=%i|%P|%j|%u|%T|%M|%D|%R", "--noheader")
    docker_argv = ("docker", "ps", "-a", "--format", "{{.ID}}|{{.Names}}|{{.Image}}|{{.Status}}|{{.Ports}}")
    systemd_argv = ("systemctl", "list-units", "--type=service", "--state=failed", "--no-pager", "--no-legend", "--plain")

    runner = _FakeRunner(
        {
            gpu_argv: {
                "ok": True,
                "returncode": 0,
                "stdout": "0, NVIDIA H100, 82 %, 45120 MiB, 81559 MiB, 64, 310 W\n1, NVIDIA H100, 0 %, 4 MiB, 81559 MiB, 33, 72 W\n",
                "stderr": "",
            },
            slurm_argv: {
                "ok": True,
                "returncode": 0,
                "stdout": "1042|gpu|train-llm|alice|RUNNING|02:14:00|2|node[01-02]\n1043|gpu|eval|bob|PENDING|0:00|1|(Resources)\n",
                "stderr": "",
            },
            docker_argv: {
                "ok": True,
                "returncode": 0,
                "stdout": "abc123|vllm|vllm/vllm:latest|Up 3 hours|8000/tcp\n",
                "stderr": "",
            },
            systemd_argv: {
                "ok": True,
                "returncode": 0,
                "stdout": "nginx.service loaded failed failed A high performance web server\n",
                "stderr": "",
            },
        }
    )
    services = ApplicationServices(db, runner_factory=lambda: runner)

    # Resolve recommends matching host services without invoking SSH.
    resolved = services.plugins.resolve(server_identifiers=["gpu01"])
    recommended_keys = {p["plugin_key"] for p in resolved["hosts"][0]["recommended"]}
    assert {"official.service-gpu", "official.service-slurm", "official.service-docker"} <= recommended_keys
    assert runner.calls == []

    # GPU status
    gpu_res = services.plugins.invoke("gpu01", "official.service-gpu", operation_id="status")
    assert gpu_res["ok"] is True
    assert gpu_res["blocks"][0]["kind"] == "metrics"
    assert gpu_res["blocks"][0]["items"][0]["value"] == "2"
    assert gpu_res["blocks"][1]["kind"] == "table"
    assert len(gpu_res["blocks"][1]["rows"]) == 2
    assert gpu_res["blocks"][1]["rows"][0][1] == "NVIDIA H100"

    # Slurm queue
    slurm_res = services.plugins.invoke("gpu01", "official.service-slurm", operation_id="queue")
    assert slurm_res["blocks"][0]["items"] == [
        {"label": "Jobs", "value": "2", "unit": None, "tone": "neutral"},
        {"label": "Running", "value": "1", "unit": None, "tone": "neutral"},
    ]

    # Docker containers
    docker_res = services.plugins.invoke("gpu01", "official.service-docker", operation_id="containers")
    assert docker_res["blocks"][1]["rows"][0][1] == "vllm"

    # systemd failed
    sys_res = services.plugins.invoke("gpu01", "official.service-systemd", operation_id="failed")
    assert sys_res["blocks"][1]["rows"][0][0] == "nginx.service"

    # Audit log recorded plugin invocations without leaking stdout payloads.
    events = audit.read_events(limit=20)
    event_names = [e["event"] for e in events]
    assert "plugin_invoke" in event_names
    assert "plugin_invoke_result" in event_names
    raw_log = audit.audit_path().read_text(encoding="utf-8")
    assert "NVIDIA H100" not in raw_log
    assert "train-llm" not in raw_log


def test_webui_tunnel_plugin_uses_local_metadata_without_ssh(tmp_path, monkeypatch):
    monkeypatch.setenv("SSM_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("SSM_RUNTIME_DIR", str(tmp_path / "run"))
    db = Database(tmp_path / "manager.db")
    db.create_server(alias="lab", hostname="lab.example", username="u", tags=["webui"])
    db.create_tunnel("lab", name="lab-jupyter", kind="local", forward="8888:127.0.0.1:8888", notes="Notebook")

    def forbid_runner():
        raise AssertionError("local_metadata plugin must never instantiate SSHRunner")

    services = ApplicationServices(db, runner_factory=forbid_runner)
    res = services.plugins.invoke("lab", "official.service-webui-tunnel")
    assert res["ok"] is True
    kinds = [b["kind"] for b in res["blocks"]]
    assert "tunnel_hint" in kinds
    hint = next(b for b in res["blocks"] if b["kind"] == "tunnel_hint")
    assert hint["tunnel_name"] == "lab-jupyter"
    assert hint["command"] == "hoploom tunnel open lab-jupyter"


def test_declarative_media_and_binary_text_detection():
    png = _tiny_png(4, 5)
    op = {"id": "preview", "title": "Image", "transform": {"parser": "media_bytes", "view": {"kind": "media", "title": "Img"}}}
    res = run_declarative_transform(op, {"raw_bytes": png, "filename": "plot.png"})
    media = next(b for b in res["blocks"] if b["kind"] == "media")
    assert media["media_type"] == "image/png"
    assert media["width"] == 4 and media["height"] == 5

    text_op = {"id": "preview", "title": "Text", "transform": {"parser": "raw_text", "view": {"kind": "code", "title": "Text"}}}
    bin_res = run_declarative_transform(text_op, {"raw_bytes": b"\x00\x01\x02ELF", "filename": "a.bin"})
    assert bin_res["blocks"][0]["kind"] == "notice"
    assert "Binary" in bin_res["blocks"][0]["message"]


def test_cli_plugin_list_resolve_attach_and_doctor(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("SSM_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("SSM_RUNTIME_DIR", str(tmp_path / "run"))
    monkeypatch.setenv("SSM_PLUGINS_DIR", str(tmp_path / "plugins"))
    db = Database(tmp_path / "manager.db")
    db.create_server(alias="box1", hostname="box1.example", username="u", tags=["gpu"])

    assert cli.main(["plugin", "list", "--json"]) == 0
    listed = json.loads(capsys.readouterr().out)
    assert len(listed) >= 7

    assert cli.main(["plugin", "attach", "official.service-gpu", "box1", "--json"]) == 0
    attached = json.loads(capsys.readouterr().out)
    assert [s["alias"] for s in attached["servers"]] == ["box1"]

    assert cli.main(["plugin", "resolve", "--server", "box1", "--file", "report.md", "--json"]) == 0
    resolved = json.loads(capsys.readouterr().out)
    assert resolved["hosts"][0]["bound"][0]["plugin_key"] == "official.service-gpu"
    assert resolved["file_matches"][0]["plugin_key"] == "official.preview-text"

    assert cli.main(["plugin", "run", "box1", "official.service-webui-tunnel", "--json"]) == 0
    run_out = json.loads(capsys.readouterr().out)
    assert run_out["ok"] is True
    assert any(b["kind"] == "tunnel_hint" for b in run_out["blocks"])

    doctor_out = cli.run_doctor(db)
    assert "plugins" in doctor_out
    assert doctor_out["plugins"]["builtin"] == 7
    assert doctor_out["plugins"]["required"] is False


def file_blocks(name, content, **metadata):
    op = {"id": "preview", "transform": {"parser": "raw_text", "view": {"kind": "code"}}}
    return run_declarative_transform(op, {"filename": name, "raw_bytes": content, **metadata})


@pytest.mark.parametrize("ext,sep", [("CSV", ","), ("tsv", "\t")])
def test_results_table_and_source_share_one_slice(ext, sep):
    source = f'\ufeffname{sep}value\r\n"张{sep}三"{sep}"first\nsecond"\r\nb{sep}"a""b"\r\n'
    result = file_blocks("results." + ext, source.encode())
    assert [b["kind"] for b in result["blocks"]] == ["code", "table"]
    code, table = result["blocks"]
    assert code["text"] == source
    assert table["columns"] == ["name", "value"]
    expected_name = "张,三" if sep == "," else "张 三"
    assert table["rows"] == [[expected_name, "first second"], ["b", 'a"b']]
    assert table["total_rows"] == 2 and not result["truncated"]


@pytest.mark.parametrize("ext,sep", [("csv", ","), ("tsv", "\t")])
def test_result_line_cap_preserves_record_boundaries(ext, sep):
    prefix = f"name{sep}value\r\nA{sep}23\u2028B{sep}45\r\n"
    result = file_blocks("jobs." + ext, (prefix + f"C{sep}1\r\n" * 5000).encode())
    assert result["truncated"] and result["blocks"][0]["text"].startswith(prefix)
    assert "table" not in {block["kind"] for block in result["blocks"]}


def test_results_preview_never_invents_an_incomplete_record():
    for incomplete in [b"b,partial", b'b,"partial\n', b"b,"]:
        result = file_blocks("jobs.csv", b"job,state\na,done\n" + incomplete, truncated=True)
        table = next(b for b in result["blocks"] if b["kind"] == "table")
        assert table["rows"] == [["a", "done"]] and table["truncated"]
    sample = file_blocks("jobs.tsv", b"job\tstate\n" + b"a\tdone\n" * 600)
    assert sample["truncated"]
    assert len(sample["blocks"][1]["rows"]) == 200
    assert not sample["blocks"][0]["truncated"]


@pytest.mark.parametrize("content", [
    b"", b"not delimited\none column\n", b"x,y\none\n", b'a,b\n"partial\n',
    b'a,a\n1,2\n', b'x,y\n1,\xff\n', b'x,y\n1,' + b'a' * 513, b'a,' * 35 + b'b\n',
])
def test_unreliable_results_stay_source_only(content):
    blocks = file_blocks("results.csv", content)["blocks"]
    assert [block["kind"] for block in blocks] == ["code"]
    assert not any(b["kind"] == "table" for b in file_blocks("results.csv", b"x,y\n1,2\n", offset=8)["blocks"])


def test_r_project_sources_are_inert_code():
    for name, language in [("job.R", "r"), ("job.Rmd", "rmarkdown"), ("report.qmd", "quarto")]:
        blocks = file_blocks(name, b"# Heading\n<script>test</script>\n")["blocks"]
        assert len(blocks) == 1 and blocks[0]["kind"] == "code"
        assert blocks[0]["language"] == language
