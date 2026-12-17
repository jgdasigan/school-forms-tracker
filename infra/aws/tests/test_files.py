import re
import unittest
from io import BytesIO
from unittest.mock import Mock

from botocore.exceptions import ClientError
from fastapi import HTTPException

from app.aws_files import S3Files
from app.lesson_files import MAX_FILE_BYTES, validate_attachment


class S3TransferTests(unittest.TestCase):
    def setUp(self):
        self.client = Mock()
        self.files = S3Files(self.client, "private-files")

    def test_lesson_upload_keeps_the_existing_ten_mib_limit(self):
        size = MAX_FILE_BYTES
        self.assertEqual(size, 10 * 1024 * 1024)
        upload, post = self.files.start_upload("application/pdf", size)
        self.assertRegex(upload.key, re.compile(r"^uploads/[0-9a-f]{32}$"))
        self.assertIs(post, self.client.generate_presigned_post.return_value)
        self.assertIn(["content-length-range", 1, size], self.client.generate_presigned_post.call_args.kwargs["Conditions"])
        self.assertIn({"Content-Type": "application/pdf"}, self.client.generate_presigned_post.call_args.kwargs["Conditions"])

    def test_promotion_uses_the_validated_object_and_downloads_are_private(self):
        upload, _ = self.files.start_upload("application/pdf", 10)
        stream = BytesIO(b"%PDF-1")
        self.client.get_object.return_value = {
            "Body": stream, "ETag": '"etag"', "ContentType": "application/pdf", "ContentLength": 6,
        }
        checked = self.files.read_upload(upload)
        self.assertEqual(validate_attachment("lesson.pdf", checked.data), ("lesson.pdf", "application/pdf", b"%PDF-1"))
        self.assertTrue(stream.closed)
        key = self.files.promote_upload(upload, checked)
        self.assertRegex(key, r"^files/[0-9a-f]{32}$")
        self.assertEqual(self.client.copy_object.call_args.kwargs["CopySourceIfMatch"], '"etag"')
        self.assertEqual(self.client.copy_object.call_args.kwargs["CopySource"]["Key"], upload.key)
        self.files.download_url(key, "School réports.pdf")
        params = self.client.generate_presigned_url.call_args.kwargs["Params"]
        self.assertEqual(params["ResponseCacheControl"], "no-store")
        self.assertEqual(params["ResponseContentDisposition"], "attachment; filename*=UTF-8''School%20r%C3%A9ports.pdf")
        with self.assertRaises(ValueError):
            self.files.download_url(upload.key, "unverified.pdf")

    def test_replaced_or_oversize_upload_cannot_be_promoted(self):
        upload, _ = self.files.start_upload("application/pdf", 6)
        stream = BytesIO(b"%PDF-too-large")
        self.client.get_object.return_value = {
            "Body": stream, "ETag": '"old"', "ContentType": "application/pdf", "ContentLength": 13,
        }
        with self.assertRaises(HTTPException) as error:
            self.files.read_upload(upload)
        self.assertEqual(error.exception.status_code, 413)
        self.assertTrue(stream.closed)

        self.client.get_object.return_value.update(Body=BytesIO(b"%PDF-1"), ContentLength=6)
        checked = self.files.read_upload(upload)
        self.client.copy_object.side_effect = ClientError({"Error": {"Code": "PreconditionFailed"}}, "CopyObject")
        with self.assertRaises(HTTPException) as error:
            self.files.promote_upload(upload, checked)
        self.assertEqual(error.exception.status_code, 409)

    def test_large_generated_pdf_returns_an_object_key_instead_of_inline_bytes(self):
        body = b"%PDF-" + bytes(7 * 1024 * 1024)
        key = self.files.store_generated(body, "application/pdf")
        self.client.put_object.assert_called_once_with(
            Bucket="private-files", Key=key, Body=body, ContentType="application/pdf", CacheControl="no-store",
        )
        self.files.download_url(key, "class-list.pdf", inline=True)
        disposition = self.client.generate_presigned_url.call_args.kwargs["Params"]["ResponseContentDisposition"]
        self.assertEqual(disposition, "inline; filename*=UTF-8''class-list.pdf")

    def test_ephemeral_pdf_uses_a_separate_expiring_prefix(self):
        key = self.files.store_generated(b"%PDF-ephemeral", "application/pdf", temporary=True)
        self.assertRegex(key, r"^downloads/[0-9a-f]{32}$")
        self.files.download_url(key, "preview.pdf")
        self.assertEqual(self.client.generate_presigned_url.call_args.kwargs["Params"]["Key"], key)
