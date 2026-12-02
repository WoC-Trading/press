# Copyright (c) 2022, Frappe and Contributors
# See license.txt

from unittest.mock import Mock, patch

import frappe
from frappe.tests.utils import FrappeTestCase

from press.press.doctype.agent_job.agent_job import AgentJob
from press.press.doctype.site.site import site_cleanup_after_archive
from press.press.doctype.site.test_site import create_test_site
from press.press.doctype.site_domain.test_site_domain import create_test_site_domain
from press.press.doctype.site_replication.site_replication import update_from_site


def create_test_blocked_domain(subdomain: str, root_domain: str | None = None, block_for_all: bool = False):
	return frappe.get_doc(
		{
			"doctype": "Blocked Domain",
			"name": subdomain,
			"root_domain": root_domain,
			"block_for_all": block_for_all,
		}
	).insert()


@patch.object(AgentJob, "enqueue_http_request", new=Mock())
@patch("press.press.doctype.site.site._change_dns_record", new=Mock())
@patch("press.press.doctype.site_replication.site_replication.prepare_site", new=Mock(return_value={}))
@patch("press.press.doctype.site_replication.site_replication._new", new=Mock(return_value={}))
class TestSiteReplication(FrappeTestCase):
	def setUp(self):
		super().setUp()
		self.template = create_test_site("template-site")
		self.domain = frappe.db.get_single_value("Press Settings", "domain")

	def tearDown(self):
		frappe.db.rollback()

	def replicate(self, subdomain: str):
		return frappe.get_doc(
			{"doctype": "Site Replication", "site": self.template.name, "subdomain": subdomain}
		).insert()

	def assert_refused(self, subdomain: str, message: str):
		with self.assertRaises(frappe.ValidationError) as raised:
			self.replicate(subdomain)
		self.assertEqual(str(raised.exception), message)
		self.assertFalse(frappe.db.exists("Site Replication", {"subdomain": subdomain}))

	def not_available(self, subdomain: str) -> str:
		return f"{subdomain}.{self.domain} is not available. Please choose another subdomain."

	def copy_creates_site(self, subdomain: str):
		"""Make the mocked copy create its new site, as the real one does after the checks."""

		def create_the_new_site(*args):
			return {"site": create_test_site(subdomain, new=True).name}

		return patch(
			"press.press.doctype.site_replication.site_replication._new",
			new=Mock(side_effect=create_the_new_site),
		)

	def test_a_name_blocked_for_every_root_domain_is_refused(self):
		create_test_blocked_domain("frontend", block_for_all=True)
		self.assert_refused("frontend", self.not_available("frontend"))

	def test_a_name_blocked_for_this_root_domain_is_refused(self):
		create_test_blocked_domain("frontend", root_domain=self.domain)
		self.assert_refused("frontend", self.not_available("frontend"))

	def test_a_name_taken_by_a_site_that_is_not_archived_is_refused(self):
		create_test_site("taken-site")
		self.assert_refused("taken-site", self.not_available("taken-site"))

	def test_a_name_taken_by_the_custom_domain_of_another_site_is_refused(self):
		other_site = create_test_site("custom-owner")
		create_test_site_domain(other_site.name, f"shop-client.{self.domain}")
		self.assert_refused("shop-client", self.not_available("shop-client"))

	def test_a_name_shorter_than_five_characters_is_refused_before_the_copy_starts(self):
		self.assert_refused("xops", "Subdomain too short. Use 5 or more characters")

	def test_the_name_of_an_archived_site_can_be_used_for_a_new_copy(self):
		old_site = create_test_site("old-client")
		old_site.db_set("status", "Archived")
		site_cleanup_after_archive(old_site.name)

		with self.copy_creates_site("old-client"):
			replication = self.replicate("old-client")

		new_site = frappe.db.get_value("Site Replication", replication.name, "new_site")
		self.assertEqual(new_site, f"old-client.{self.domain}")
		self.assertTrue(frappe.db.exists("Site", f"old-client.{self.domain}.archived"))

	def test_a_started_copy_is_saved_as_running_with_its_new_site(self):
		"""The record used to stay Not Started: the save in after_insert ran the name check, which found the new site."""
		with self.copy_creates_site("client-one"):
			replication = self.replicate("client-one")

		saved = frappe.db.get_value(
			"Site Replication", replication.name, ["status", "new_site"], as_dict=True
		)
		self.assertEqual((saved.status, saved.new_site), ("Running", f"client-one.{self.domain}"))

	def test_the_status_job_marks_a_copy_successful_when_its_new_site_is_active(self):
		new_site = create_test_site("client-two")
		replication = self.replicate("client-two-copy")
		replication.db_set({"status": "Running", "new_site": new_site.name})

		update_from_site()

		self.assertEqual(frappe.db.get_value("Site Replication", replication.name, "status"), "Success")

	def test_the_status_job_marks_a_copy_failed_when_its_new_site_was_archived(self):
		new_site = create_test_site("client-three")
		new_site.db_set("status", "Archived")
		replication = self.replicate("client-three-copy")
		replication.db_set({"status": "Running", "new_site": new_site.name})

		update_from_site()

		self.assertEqual(frappe.db.get_value("Site Replication", replication.name, "status"), "Failure")
