from html.parser import HTMLParser
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory

from django.conf import settings
from django.contrib.auth import get_user_model
from django.test import SimpleTestCase, TestCase
from django.urls import reverse

from companies.models import Company
from contacts.models import Contact
from jobs.models import JobOpportunity, SavedJob


class LinkParser(HTMLParser):
    def __init__(self, html):
        super().__init__()
        self.links = []
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        if tag == 'a':
            self.links.append(dict(attrs))


class ExternalLinkPageTests(TestCase):
    def test_external_link_fields_open_separately_without_changing_crm_navigation(self):
        user = get_user_model().objects.create_user('external-links-owner')
        workspace = user.memberships.get().workspace
        company = Company.objects.create(workspace=workspace, name='Acme', website='https://company.example/')
        contact = Contact.objects.create(workspace=workspace, first_name='Alex', company=company,
                                         linkedin_url='https://www.linkedin.com/in/alex/')
        job = JobOpportunity.objects.create(workspace=workspace, company=company, title='Engineer',
                                            job_url='https://jobs.example/engineer')
        saved = SavedJob.objects.create(workspace=workspace, url='https://saved.example/job')
        self.client.force_login(user)
        for page, external_url in (
            (company.get_absolute_url(), company.website),
            (contact.get_absolute_url(), contact.linkedin_url),
            (job.get_absolute_url(), job.job_url),
            (saved.get_absolute_url(), saved.url),
            (reverse('exploring:list'), saved.url),
        ):
            with self.subTest(page=page):
                response = self.client.get(page)
                self.assertEqual(response.status_code, 200)
                links = LinkParser(response.content.decode()).links
                external = next(link for link in links if link.get('href') == external_url)
                self.assertEqual(external['target'], '_blank')
                self.assertTrue({'noopener', 'noreferrer'} <= set(external['rel'].split()))
                for link in links:
                    if link.get('href') == reverse('jobs:list'):
                        self.assertNotIn('target', link)
                self.assertContains(response, 'js/external-links.js')


class ExternalLinkInteractionTests(SimpleTestCase):
    def test_existing_dynamic_and_htmx_links_open_separately(self):
        runtime = shutil.which('node')
        jsc = Path('/System/Library/Frameworks/JavaScriptCore.framework/Versions/A/Helpers/jsc')
        if not runtime and jsc.is_file():
            runtime = str(jsc)
        if not runtime:
            self.skipTest('Node or JavaScriptCore is needed to exercise link interactions.')
        harness = """
function assert(value, message) { if (!value) throw new Error(message); }
function anchor(protocol, origin, target = '') {
  const relations = new Set(['nofollow']);
  return {protocol, origin, target, relations,
    relList: {add(...values) { values.forEach(value => relations.add(value)); }},
    closest() { return this; }, matches() { return true; }, querySelectorAll() { return []; }};
}
const external = anchor('https:', 'https://company.example', '_self');
const differentPort = anchor('https:', 'https://crm.example:8443');
const differentProtocol = anchor('http:', 'http://crm.example');
const internal = anchor('https:', 'https://crm.example');
const fragment = anchor('https:', 'https://crm.example');
const special = ['mailto:', 'tel:', 'javascript:', 'ftp:'].map(protocol => anchor(protocol, 'null'));
const listeners = {};
globalThis.window = {location: {origin: 'https://crm.example'}};
globalThis.document = {
  querySelectorAll() { return [external, differentPort, differentProtocol, internal, fragment, ...special]; },
  addEventListener(name, callback, capture) { listeners[name] = {callback, capture}; }
};
"""
        scenarios = """
function assertExternal(link) {
  assert(link.target === '_blank', 'External links must keep the CRM open');
  assert(link.relations.has('noopener') && link.relations.has('noreferrer'), 'New tabs must have safe relations');
  assert(link.relations.has('nofollow'), 'Existing relations must be preserved');
}
[external, differentPort, differentProtocol].forEach(assertExternal);
[internal, fragment, ...special].forEach(link => assert(link.target === '', 'Internal and non-web links keep normal navigation'));
for (const name of ['click', 'auxclick']) {
  assert(listeners[name].capture === true, 'Handle links before navigation');
  const dynamic = anchor('https:', 'https://new.example');
  listeners[name].callback({target: {closest() { return dynamic; }}});
  assertExternal(dynamic);
  listeners[name].callback({target: internal});
  assert(internal.target === '', 'Internal navigation must stay in the CRM tab');
  listeners[name].callback({target: {}});
}
const loaded = anchor('https:', 'https://loaded.example');
listeners['htmx:load'].callback({detail: {elt: {querySelectorAll() { return [loaded]; }}}});
assertExternal(loaded);
const loadedRoot = anchor('https:', 'https://root.example');
listeners['htmx:load'].callback({detail: {elt: loadedRoot}});
assertExternal(loadedRoot);
"""
        with TemporaryDirectory() as directory:
            script = Path(directory) / 'external-links.js'
            script.write_text(harness + (settings.BASE_DIR / 'static/js/external-links.js').read_text() + scenarios)
            result = subprocess.run([runtime, str(script)], capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
