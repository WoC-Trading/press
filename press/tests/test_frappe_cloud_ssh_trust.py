# Copyright (c) 2026, Frappe and Contributors
# See license.txt

import os

import frappe
from frappe.tests.utils import FrappeTestCase


def cloud_init_path() -> str:
	# get_app_path turns "-" into "_", so the file name is joined after it
	return os.path.join(
		frappe.get_app_path("press", "press", "doctype", "virtual_machine"), "cloud-init.yml.jinja2"
	)


def server_setup_files() -> list[str]:
	"""The playbooks and the cloud-init template, which set up every server Press makes."""
	files = [cloud_init_path()]
	for folder, _, names in os.walk(frappe.get_app_path("press", "playbooks")):
		for name in names:
			files.append(os.path.join(folder, name))
	return files


def files_containing(text: str) -> list[str]:
	found = []
	for path in server_setup_files():
		with open(path, errors="ignore") as f:
			if text in f.read():
				found.append(os.path.relpath(path, frappe.get_app_path("press")))
	return found


class TestFrappeCloudSSHTrust(FrappeTestCase):
	def test_server_setup_never_downloads_the_frappe_cloud_ssh_certificate_authority(self):
		self.assertEqual(files_containing("cloud.frappe.io/files/ca.pub"), [])

	def test_cloud_init_does_not_make_sshd_trust_a_certificate_authority(self):
		with open(cloud_init_path()) as f:
			self.assertNotIn("TrustedUserCAKeys", f.read())

	def test_login_banners_do_not_name_frappe_technologies(self):
		self.assertEqual(files_containing("Frappe Technologies"), [])
