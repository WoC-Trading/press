# Copyright (c) 2026, Frappe and Contributors
# See license.txt

from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase

from press.api.site import get_upload_link, multipart_exit
from press.press.doctype.remote_file.remote_file import (
	delete_s3_files,
	poll_file_statuses,
	poll_file_statuses_from_bucket,
)

FSN = "https://fsn1.your-objectstorage.com"
NBG = "https://nbg1.your-objectstorage.com"
MODULE = "press.press.doctype.remote_file.remote_file"


def set_buckets(uploads_endpoint=None):
	frappe.db.set_single_value(
		"Press Settings",
		{
			"aws_s3_bucket": "backups",
			"backup_region": "ap-south-1",
			"offsite_backups_access_key_id": "b",
			"remote_uploads_bucket": "uploads",
			"remote_access_key_id": "a",
			"region_name": "fsn1",
			"remote_uploads_endpoint": uploads_endpoint,
		},
	)


def create_backup_bucket(name, region, endpoint_url):
	frappe.get_doc(
		{"doctype": "Backup Bucket", "bucket_name": name, "region": region, "endpoint_url": endpoint_url}
	).insert(ignore_if_duplicate=True)


def address(kwargs):
	return kwargs["endpoint_url"], kwargs["region_name"]


class TestHetznerUploads(FrappeTestCase):
	def tearDown(self):
		frappe.db.rollback()

	def upload_client(self, uploads_endpoint):
		set_buckets(uploads_endpoint)
		with (
			patch("press.api.site.client") as client,
			patch("press.api.site.get_decrypted_password", return_value="secret"),
			patch("press.api.site.get_remote_key", return_value="key"),
		):
			get_upload_link("database.sql.gz")
		return client.call_args.kwargs

	def multipart_client(self, uploads_endpoint):
		set_buckets(uploads_endpoint)
		with (
			patch("press.api.site.client") as client,
			patch("press.api.site.get_decrypted_password", return_value="secret"),
		):
			multipart_exit("key", "upload-id", "abort")
		return client.call_args.kwargs

	def remote_file_client(self, uploads_endpoint):
		set_buckets(uploads_endpoint)
		remote_file = frappe.get_doc({"doctype": "Remote File", "bucket": "uploads"})
		with patch(f"{MODULE}.client") as client, patch(f"{MODULE}.get_decrypted_password", return_value="s"):
			self.assertIsNotNone(remote_file.s3_client)
		return client.call_args.kwargs

	def test_upload_link_uses_the_uploads_endpoint_and_region_name(self):
		self.assertEqual(address(self.upload_client(FSN)), (FSN, "fsn1"))

	def test_upload_link_without_an_uploads_endpoint_is_unchanged(self):
		self.assertEqual(address(self.upload_client(None)), (None, "fsn1"))

	def test_multipart_exit_uses_the_uploads_endpoint_and_region_name(self):
		self.assertEqual(address(self.multipart_client(FSN)), (FSN, "fsn1"))

	def test_multipart_exit_without_an_uploads_endpoint_keeps_ap_south_1(self):
		self.assertEqual(address(self.multipart_client(None)), (None, "ap-south-1"))

	def test_remote_file_client_for_the_uploads_bucket_uses_the_uploads_endpoint(self):
		self.assertEqual(address(self.remote_file_client(FSN)), (FSN, "fsn1"))

	def test_remote_file_client_without_an_uploads_endpoint_is_unchanged(self):
		self.assertEqual(address(self.remote_file_client(None)), (None, "ap-south-1"))

	def test_backup_bucket_record_with_the_uploads_bucket_name_still_wins(self):
		create_backup_bucket("uploads", "eu-west-1", None)
		self.assertEqual(address(self.remote_file_client(FSN)), (None, "eu-west-1"))
		frappe.db.set_value(
			"Backup Bucket", "uploads", {"replication_enabled": 1, "replication_region": "us-east-1"}
		)
		self.assertEqual(address(self.remote_file_client(FSN)), (None, "us-east-1"))


class TestHetznerBulkDelete(FrappeTestCase):
	def tearDown(self):
		frappe.db.rollback()

	def addresses_used(self, buckets):
		# delete_s3_files imports resource inside the function, so boto3 itself is patched
		with patch("boto3.resource") as resource:
			resource.return_value.Bucket.return_value.delete_objects.return_value = {"Deleted": []}
			delete_s3_files(buckets)
		return {address(c.kwargs) for c in resource.call_args_list}

	def test_bulk_delete_sends_each_bucket_endpoint_and_region(self):
		set_buckets(FSN)
		create_backup_bucket("hz-backups", "nbg1", NBG)
		sent = self.addresses_used({"uploads": ["a"], "hz-backups": ["b"], "aws-only": ["c"]})
		self.assertEqual(sent, {(FSN, "fsn1"), (NBG, "nbg1"), ("https://s3.amazonaws.com", None)})

	def test_bulk_delete_takes_a_backup_bucket_record_first(self):
		set_buckets(FSN)
		create_backup_bucket("uploads", "eu-west-1", None)
		sent = self.addresses_used({"uploads": ["a"]})
		self.assertEqual(sent, {("https://s3.amazonaws.com", None)})


def polled(name, region, endpoint_url, access_key_id):
	return {
		"name": name,
		"region": region,
		"endpoint_url": endpoint_url,
		"access_key_id": access_key_id,
		"secret_access_key": "secret",
	}


class TestHetznerDailyCheck(FrappeTestCase):
	def tearDown(self):
		frappe.db.rollback()

	def polled_buckets(self):
		with (
			patch.object(frappe, "enqueue") as enqueue,
			patch(f"{MODULE}.get_decrypted_password", return_value="secret"),
		):
			poll_file_statuses()
		return [c.kwargs["bucket"] for c in enqueue.call_args_list]

	def test_daily_check_sends_each_bucket_endpoint_and_region(self):
		set_buckets(FSN)
		create_backup_bucket("backups", "nbg1", NBG)
		buckets = self.polled_buckets()
		self.assertEqual(
			buckets[:2], [polled("backups", "nbg1", NBG, "b"), polled("uploads", "fsn1", FSN, "a")]
		)
		self.assertIn(polled("backups", "nbg1", NBG, "b"), buckets[2:])

	def test_daily_check_without_endpoints_is_unchanged(self):
		set_buckets(None)
		self.assertEqual(
			self.polled_buckets()[:2],
			[polled("backups", "ap-south-1", None, "b"), polled("uploads", "ap-south-1", None, "a")],
		)

	def test_bucket_poll_passes_the_endpoint_to_boto3(self):
		bucket = polled("uploads", "fsn1", FSN, "a")
		with (
			patch(f"{MODULE}.resource") as resource,
			patch(f"{MODULE}.delete_s3_files"),
			patch.object(frappe.db, "commit"),
		):
			resource.return_value.Bucket.return_value.objects.all.return_value = []
			poll_file_statuses_from_bucket(bucket)
		self.assertEqual(address(resource.call_args.kwargs), (FSN, "fsn1"))
