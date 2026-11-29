# Copyright (c) 2026, Frappe and Contributors
# See license.txt

import os
import shlex
import stat
import subprocess
import tempfile
from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase

from press.press.doctype.root_domain.test_root_domain import create_test_root_domain
from press.press.doctype.tls_certificate.tls_certificate import LetsEncrypt


def lets_encrypt(directory, domain, wildcard=True):
	settings = frappe._dict(
		certbot_directory=directory,
		webroot_directory=os.path.join(directory, "webroot"),
		eff_registration_email="test@example.com",
		use_staging_ca=0,
	)
	ca = LetsEncrypt(settings)
	ca.domain = f"*.{domain}" if wildcard else domain
	ca.wildcard = wildcard
	ca.rsa_key_size = 2048
	return ca


class TestHetznerCertificate(FrappeTestCase):
	def setUp(self):
		super().setUp()
		directory = tempfile.TemporaryDirectory()
		self.addCleanup(directory.cleanup)
		self.directory = directory.name
		create_test_root_domain("hz.dev", dns_provider="Hetzner")

	def tearDown(self):
		frappe.db.rollback()

	def obtain_wildcard(self, error=None):
		"""Runs _obtain_wildcard with a fake certbot that reads the credentials file while it exists."""
		runs = []

		def fake_run(command, environment=None):
			parts = shlex.split(command)
			path = parts[parts.index("--dns-hetzner-cloud-credentials") + 1]
			with open(path) as f:
				content = f.read()
			mode = stat.S_IMODE(os.stat(path).st_mode)
			runs.append(
				{
					"command": command,
					"environment": environment,
					"path": path,
					"mode": mode,
					"content": content,
				}
			)
			if error:
				raise error

		ca = lets_encrypt(self.directory, "hz.dev")
		with patch.object(ca, "run", side_effect=fake_run):
			ca._obtain_wildcard()
		return runs

	def test_wildcard_for_a_hetzner_root_domain_uses_the_hetzner_plugin_and_no_aws_variables(self):
		run = self.obtain_wildcard()[0]
		self.assertIn("--authenticator dns-hetzner-cloud", run["command"])
		self.assertNotIn("--dns-route53", run["command"])
		self.assertIsNone(run["environment"])

	def test_credentials_file_has_mode_600_and_only_the_token_line(self):
		run = self.obtain_wildcard()[0]
		self.assertEqual(run["mode"], 0o600)
		self.assertEqual(run["content"], "dns_hetzner_cloud_api_token = token\n")
		self.assertTrue(run["path"].startswith(self.directory))

	def test_credentials_file_is_deleted_after_the_run_and_after_a_failure(self):
		run = self.obtain_wildcard()[0]
		self.assertFalse(os.path.exists(run["path"]))
		with self.assertRaises(subprocess.CalledProcessError):
			self.obtain_wildcard(error=subprocess.CalledProcessError(1, "certbot"))
		self.assertEqual([name for name in os.listdir(self.directory) if name.endswith(".ini")], [])

	def test_each_run_gets_its_own_credentials_file(self):
		first = self.obtain_wildcard()[0]["path"]
		second = self.obtain_wildcard()[0]["path"]
		self.assertNotEqual(first, second)

	def test_client_domain_certificate_uses_webroot_and_reads_no_root_domain(self):
		ca = lets_encrypt(self.directory, "erp.client.com", wildcard=False)
		with (
			patch.dict(frappe.local.conf, {"developer_mode": 0}),
			patch.object(frappe, "get_doc") as get_doc,
			patch.object(ca, "run") as run,
		):
			ca._obtain_naked()
		get_doc.assert_not_called()
		self.assertIn(f"--webroot --webroot-path {ca.webroot_directory}", run.call_args.args[0])

	def test_route53_wildcard_is_unchanged(self):
		create_test_root_domain("r53.dev")
		ca = lets_encrypt(self.directory, "r53.dev")
		with patch.object(ca, "run") as run:
			ca._obtain_wildcard()
		self.assertIn("--dns-route53", run.call_args.args[0])
		self.assertEqual(run.call_args.kwargs["environment"]["AWS_ACCESS_KEY_ID"], "a")
