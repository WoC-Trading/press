# Copyright (c) 2026, Frappe and Contributors
# See license.txt

from unittest.mock import Mock, patch

from frappe.tests.utils import FrappeTestCase

from press.utils.dns import _change_dns_record


def hetzner_domain():
	domain = Mock(generic_dns_provider=False, dns_provider="Hetzner")
	domain.name = "hz.dev"  # Mock(name=...) names the mock, it doesn't set the attribute
	return domain


class TestChangeDNSRecordHetzner(FrappeTestCase):
	def change(self, domain, method):
		with patch("press.utils.dns.boto3.client") as boto3_client:
			_change_dns_record(method, domain, "n1.hz.dev", record_name="site.hz.dev")
		boto3_client.assert_not_called()

	def test_upsert_of_a_site_record_goes_to_hetzner_with_ttl_600(self):
		domain = hetzner_domain()
		self.change(domain, "UPSERT")
		domain.upsert_hetzner_record.assert_called_once_with("site.hz.dev", "CNAME", "n1.hz.dev", 600)

	def test_delete_of_a_site_record_goes_to_hetzner(self):
		domain = hetzner_domain()
		self.change(domain, "DELETE")
		domain.delete_hetzner_record.assert_called_once_with("site.hz.dev", "CNAME", "n1.hz.dev")
		domain.upsert_hetzner_record.assert_not_called()

	def test_hetzner_error_is_logged_as_hetzner_dns_record_error(self):
		domain = hetzner_domain()
		domain.upsert_hetzner_record.side_effect = Exception("down")
		with patch("press.utils.dns.log_error") as log_error:
			self.change(domain, "UPSERT")
		self.assertEqual(log_error.call_args.args[0], "Hetzner DNS Record Error")

	def test_generic_root_domain_changes_no_record(self):
		domain = Mock(generic_dns_provider=True, dns_provider="Generic")
		self.change(domain, "UPSERT")
		domain.upsert_hetzner_record.assert_not_called()
		domain.delete_hetzner_record.assert_not_called()
