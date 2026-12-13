"""تست عملیات IPP (لایه‌ی protocol) با پرینتر ساختگی."""

import io
import time

import pytest
from PIL import Image

from printbridge.jobs import JobManager
from printbridge.ipp import codec
from printbridge.ipp.codec import (
    GRP_JOB,
    GRP_OPERATION,
    GRP_PRINTER,
    GRP_UNSUPPORTED,
    Op,
    Status,
    VT,
    parse_message,
)
from printbridge.ipp.ops import IppHandler
from printbridge.platform_stub import StubBackend


def tiny_png() -> bytes:
    img = Image.new("RGB", (20, 20), (200, 30, 30))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def build_request(op, groups, data=b"", version=(2, 0), req_id=1):
    b = codec.ResponseBuilder(version, req_id, op)
    for tag, items in groups:
        b.start_group(tag)
        for item in items:
            if len(item) == 3:
                name, value, vtag = item
                b.add(name, value, vtag)
            else:  # (name, value1, value2, ...) چندمقداری
                name, vtag, values = item[0], item[1], item[2:]
                for v in values:
                    b.add(name, v, vtag)
    return b.to_bytes() + data


def op_attrs(extra=None):
    items = [
        ("attributes-charset", "utf-8", VT.CHARSET),
        ("attributes-natural-language", "en-us", VT.NATURAL_LANGUAGE),
    ]
    items.extend(extra or [])
    return (GRP_OPERATION, items)


@pytest.fixture()
def env(tmp_path):
    backend = StubBackend(tmp_path / "out")
    jobs = JobManager(backend, max_upload_bytes=5 * 1024 * 1024)
    jobs.start()
    handler = IppHandler(
        jobs, backend, host_provider=lambda: ("testhost", "192.168.1.10", 8630)
    )
    yield backend, jobs, handler
    jobs.stop()


def wait_done(jobs, job_id, timeout=10.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        job = jobs.get(job_id)
        if job and job.status in ("done", "error", "canceled"):
            return job
        time.sleep(0.05)
    raise AssertionError("job did not finish")


class TestGetPrinterAttributes:
    def test_success(self, env):
        _, _, handler = env
        raw = build_request(Op.GET_PRINTER_ATTRIBUTES, [op_attrs()])
        resp = parse_message(handler.handle(raw))
        assert resp.code == Status.OK
        pg = resp.group(GRP_PRINTER)
        assert pg is not None
        assert pg.get("printer-uri-supported").value == "ipp://192.168.1.10:8630/ipp/print"
        assert pg.get("printer-state").value in (3, 4)
        assert pg.get("printer-is-accepting-jobs").value is True
        ops = pg.get("operations-supported").all_values()
        assert Op.PRINT_JOB in ops and Op.GET_PRINTER_ATTRIBUTES in ops
        formats = pg.get("document-format-supported").all_values()
        assert "application/pdf" in formats
        assert pg.get("ipp-versions-supported").all_values() == ["1.0", "1.1", "2.0"]
        # charset در پاسخ باید echo شود
        assert resp.op("attributes-charset") == "utf-8"

    def test_echo_client_printer_uri(self, env):
        _, _, handler = env
        raw = build_request(
            Op.GET_PRINTER_ATTRIBUTES,
            [
                op_attrs(
                    [("printer-uri", "ipp://myhost.local:8630/ipp/print", VT.URI)]
                )
            ],
        )
        resp = parse_message(handler.handle(raw))
        assert (
            resp.group(GRP_PRINTER).get("printer-uri-supported").value
            == "ipp://myhost.local:8630/ipp/print"
        )


class TestPrintJob:
    def test_print_png_and_complete(self, env):
        backend, jobs, handler = env
        raw = build_request(
            Op.PRINT_JOB,
            [
                op_attrs(
                    [
                        ("printer-uri", "ipp://192.168.1.10:8630/ipp/print", VT.URI),
                        ("job-name", "test.png", VT.NAME_WO_LANGUAGE),
                        ("document-format", "image/png", VT.MIME_MEDIA_TYPE),
                    ]
                )
            ],
            data=tiny_png(),
        )
        resp = parse_message(handler.handle(raw))
        assert resp.code == Status.OK
        job_id = resp.group(GRP_JOB).get("job-id").value
        assert isinstance(job_id, int)
        assert resp.group(GRP_JOB).get("job-state").value in (3, 5)
        job = wait_done(jobs, job_id)
        assert job.status == "done"
        # پاسخ Get-Job-Attributes: completed
        raw2 = build_request(
            Op.GET_JOB_ATTRIBUTES,
            [
                op_attrs(
                    [
                        ("printer-uri", "ipp://x/ipp/print", VT.URI),
                        ("job-id", job_id, VT.INTEGER),
                    ]
                )
            ],
        )
        resp2 = parse_message(handler.handle(raw2))
        assert resp2.code == Status.OK
        assert resp2.group(GRP_JOB).get("job-state").value == 9

    def test_unsupported_document_format(self, env):
        _, _, handler = env
        raw = build_request(
            Op.PRINT_JOB,
            [
                op_attrs(
                    [
                        ("document-format", "application/postscript", VT.MIME_MEDIA_TYPE)
                    ]
                )
            ],
            data=b"%!PS",
        )
        resp = parse_message(handler.handle(raw))
        assert resp.code == Status.CLIENT_DOC_FORMAT_NOT_SUPPORTED
        uns = resp.group(GRP_UNSUPPORTED)
        assert uns is not None and uns.get("document-format") is not None

    def test_missing_data(self, env):
        _, _, handler = env
        raw = build_request(Op.PRINT_JOB, [op_attrs()], data=b"")
        resp = parse_message(handler.handle(raw))
        assert resp.code == Status.CLIENT_BAD_REQUEST

    def test_octet_stream_autosense(self, env):
        backend, jobs, handler = env
        raw = build_request(
            Op.PRINT_JOB,
            [
                op_attrs(
                    [
                        (
                            "document-format",
                            "application/octet-stream",
                            VT.MIME_MEDIA_TYPE,
                        )
                    ]
                )
            ],
            data=tiny_png(),
        )
        resp = parse_message(handler.handle(raw))
        assert resp.code == Status.OK
        job = wait_done(jobs, resp.group(GRP_JOB).get("job-id").value)
        assert job.status == "done"
        assert job.doc_format == "image/png"

    def test_copies_and_quality(self, env):
        backend, jobs, handler = env
        raw = build_request(
            Op.PRINT_JOB,
            [
                op_attrs(
                    [
                        ("printer-uri", "ipp://h/ipp/print", VT.URI),
                        ("document-format", "image/png", VT.MIME_MEDIA_TYPE),
                    ]
                ),
                (
                    GRP_JOB,
                    [
                        ("copies", 2, VT.INTEGER),
                        ("print-quality", 3, VT.ENUM),  # draft
                    ],
                ),
            ],
            data=tiny_png(),
        )
        resp = parse_message(handler.handle(raw))
        assert resp.code == Status.OK
        job = wait_done(jobs, resp.group(GRP_JOB).get("job-id").value)
        assert job.copies == 2
        assert job.quality == "draft"
        # stub به‌ازای هر صفحه ×۲ نسخه فایل می‌سازد
        out_files = list((backend.output_dir).rglob("page-*.png"))
        assert len(out_files) == 2

    def test_unique_job_ids(self, env):
        _, jobs, handler = env
        ids = set()
        for _ in range(3):
            raw = build_request(
                Op.PRINT_JOB,
                [
                    op_attrs(
                        [("document-format", "image/png", VT.MIME_MEDIA_TYPE)]
                    )
                ],
                data=tiny_png(),
            )
            resp = parse_message(handler.handle(raw))
            assert resp.code == Status.OK
            ids.add(resp.group(GRP_JOB).get("job-id").value)
        assert len(ids) == 3, "شناسه‌های کار باید یکتا باشند"

    def test_bad_copies_fidelity_true(self, env):
        _, _, handler = env
        raw = build_request(
            Op.PRINT_JOB,
            [
                op_attrs(
                    [
                        ("ipp-attribute-fidelity", True, VT.BOOLEAN),
                        ("document-format", "image/png", VT.MIME_MEDIA_TYPE),
                    ]
                ),
                (GRP_JOB, [("copies", 0, VT.INTEGER)]),
            ],
            data=tiny_png(),
        )
        resp = parse_message(handler.handle(raw))
        assert resp.code == Status.CLIENT_ATTRS_OR_VALUES_NOT_SUPPORTED
        assert resp.group(GRP_UNSUPPORTED).get("copies") is not None

    def test_bad_copies_fidelity_false_creates_job(self, env):
        _, jobs, handler = env
        raw = build_request(
            Op.PRINT_JOB,
            [
                op_attrs(
                    [("document-format", "image/png", VT.MIME_MEDIA_TYPE)]
                ),
                (GRP_JOB, [("copies", 0, VT.INTEGER)]),
            ],
            data=tiny_png(),
        )
        resp = parse_message(handler.handle(raw))
        assert resp.code == Status.OK_IGNORED_OR_SUBSTITUTED
        assert resp.group(GRP_UNSUPPORTED).get("copies") is not None
        job = wait_done(jobs, resp.group(GRP_JOB).get("job-id").value)
        assert job.status == "done"
        assert job.copies == 1


class TestCreateSendDocument:
    def test_create_then_send(self, env):
        _, jobs, handler = env
        raw = build_request(
            Op.CREATE_JOB,
            [
                op_attrs([("job-name", "multi.pdf", VT.NAME_WO_LANGUAGE)]),
            ],
        )
        resp = parse_message(handler.handle(raw))
        assert resp.code == Status.OK
        job_id = resp.group(GRP_JOB).get("job-id").value
        # هنوز سندی ندارد → pending-held
        assert resp.group(GRP_JOB).get("job-state").value == 4

        raw2 = build_request(
            Op.SEND_DOCUMENT,
            [
                op_attrs(
                    [
                        ("printer-uri", "ipp://h/ipp/print", VT.URI),
                        ("job-id", job_id, VT.INTEGER),
                        ("last-document", True, VT.BOOLEAN),
                        ("document-format", "image/png", VT.MIME_MEDIA_TYPE),
                    ]
                )
            ],
            data=tiny_png(),
        )
        resp2 = parse_message(handler.handle(raw2))
        assert resp2.code == Status.OK
        job = wait_done(jobs, job_id)
        assert job.status == "done"

    def test_send_document_unknown_job(self, env):
        _, _, handler = env
        raw = build_request(
            Op.SEND_DOCUMENT,
            [
                op_attrs(
                    [
                        ("job-id", 9999, VT.INTEGER),
                        ("last-document", True, VT.BOOLEAN),
                    ]
                )
            ],
            data=tiny_png(),
        )
        resp = parse_message(handler.handle(raw))
        assert resp.code == Status.CLIENT_NOT_FOUND


class TestJobQueriesAndCancel:
    def test_get_jobs_filters(self, env):
        _, jobs, handler = env
        # یک کار تمام‌شده
        raw = build_request(
            Op.PRINT_JOB,
            [
                op_attrs(
                    [("document-format", "image/png", VT.MIME_MEDIA_TYPE)]
                )
            ],
            data=tiny_png(),
        )
        resp = parse_message(handler.handle(raw))
        job_id = resp.group(GRP_JOB).get("job-id").value
        wait_done(jobs, job_id)

        # پیش‌فرض: not-completed → خالی
        raw2 = build_request(Op.GET_JOBS, [op_attrs()])
        resp2 = parse_message(handler.handle(raw2))
        assert resp2.code == Status.OK
        assert resp2.group(GRP_JOB) is None

        # which-jobs=completed → شامل کار
        raw3 = build_request(
            Op.GET_JOBS,
            [
                op_attrs([("which-jobs", "completed", VT.KEYWORD)]),
            ],
        )
        resp3 = parse_message(handler.handle(raw3))
        ids = [g.get("job-id").value for g in resp3.groups if g.tag == GRP_JOB]
        assert job_id in ids

    def test_cancel_held_job(self, env):
        _, jobs, handler = env
        raw = build_request(Op.CREATE_JOB, [op_attrs()])
        resp = parse_message(handler.handle(raw))
        job_id = resp.group(GRP_JOB).get("job-id").value

        raw2 = build_request(
            Op.CANCEL_JOB,
            [
                op_attrs(
                    [
                        ("printer-uri", "ipp://h/ipp/print", VT.URI),
                        ("job-id", job_id, VT.INTEGER),
                    ]
                )
            ],
        )
        resp2 = parse_message(handler.handle(raw2))
        assert resp2.code == Status.OK
        assert jobs.get(job_id).status == "canceled"

        raw3 = build_request(
            Op.GET_JOB_ATTRIBUTES,
            [op_attrs([("job-id", job_id, VT.INTEGER)])],
        )
        resp3 = parse_message(handler.handle(raw3))
        assert resp3.group(GRP_JOB).get("job-state").value == 7

    def test_cancel_unknown_job(self, env):
        _, _, handler = env
        raw = build_request(
            Op.CANCEL_JOB, [op_attrs([("job-id", 12345, VT.INTEGER)])]
        )
        resp = parse_message(handler.handle(raw))
        assert resp.code == Status.CLIENT_NOT_FOUND


class TestErrors:
    def test_unsupported_version(self, env):
        _, _, handler = env
        raw = build_request(Op.GET_PRINTER_ATTRIBUTES, [op_attrs()], version=(3, 0))
        resp = parse_message(handler.handle(raw))
        assert resp.code == Status.SERVER_VERSION_NOT_SUPPORTED

    def test_bad_charset(self, env):
        _, _, handler = env
        raw = build_request(
            Op.GET_PRINTER_ATTRIBUTES,
            [
                (
                    GRP_OPERATION,
                    [
                        ("attributes-charset", "iso-8859-1", VT.CHARSET),
                        ("attributes-natural-language", "en", VT.NATURAL_LANGUAGE),
                    ],
                )
            ],
        )
        resp = parse_message(handler.handle(raw))
        assert resp.code == Status.CLIENT_CHARSET_NOT_SUPPORTED

    def test_missing_charset(self, env):
        _, _, handler = env
        raw = build_request(
            Op.GET_PRINTER_ATTRIBUTES,
            [
                (
                    GRP_OPERATION,
                    [("attributes-natural-language", "en", VT.NATURAL_LANGUAGE)],
                )
            ],
        )
        resp = parse_message(handler.handle(raw))
        assert resp.code == Status.CLIENT_BAD_REQUEST

    def test_unknown_operation(self, env):
        _, _, handler = env
        raw = build_request(Op.PAUSE_PRINTER, [op_attrs()])
        resp = parse_message(handler.handle(raw))
        assert resp.code == Status.SERVER_OPERATION_NOT_SUPPORTED

    def test_validate_job(self, env):
        _, _, handler = env
        raw = build_request(
            Op.VALIDATE_JOB,
            [
                op_attrs(
                    [
                        ("printer-uri", "ipp://h/ipp/print", VT.URI),
                        ("document-format", "application/pdf", VT.MIME_MEDIA_TYPE),
                    ]
                )
            ],
        )
        resp = parse_message(handler.handle(raw))
        assert resp.code == Status.OK
