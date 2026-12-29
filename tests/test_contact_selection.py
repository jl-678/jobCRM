"""Contact selection regressions for task and activity forms."""
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory

from django.conf import settings
from django.contrib.auth import get_user_model
from django.test import SimpleTestCase, TestCase
from django.urls import reverse

from activities.forms import ActivityForm
from companies.models import Company
from contacts.models import Contact
from jobs.models import JobOpportunity, JobContact
from tasks.forms import TaskForm
from tasks.models import Task


class ContactSelectionTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = get_user_model().objects.create_user('contact-selection-owner')
        cls.workspace = cls.user.memberships.get().workspace
        cls.samplesoft = Company.objects.create(workspace=cls.workspace, name='SampleSoft')
        cls.other = Company.objects.create(workspace=cls.workspace, name='Other company')
        cls.job = JobOpportunity.objects.create(workspace=cls.workspace, company=cls.samplesoft, title='Engineer')
        cls.sam = Contact.objects.create(workspace=cls.workspace, first_name='Sam')
        JobContact.objects.create(job=cls.job, contact=cls.sam)
        cls.other_contact = Contact.objects.create(workspace=cls.workspace, company=cls.other, first_name='Alice')
        foreign_user = get_user_model().objects.create_user('contact-selection-foreign')
        cls.foreign = Contact.objects.create(workspace=foreign_user.memberships.get().workspace, first_name='Private')

    def setUp(self):
        self.client.force_login(self.user)

    def test_choices_are_checkboxes_with_company_and_job_relationships(self):
        for form_class in (TaskForm, ActivityForm):
            form = form_class(workspace=self.workspace, user=self.user)
            choices = {str(choice.data['value']): choice for choice in form['contacts']}
            sam = choices[str(self.sam.pk)]
            self.assertEqual(sam.data['type'], 'checkbox')
            self.assertFalse(sam.data['selected'])
            self.assertEqual(sam.data['attrs']['data-companies'], str(self.samplesoft.pk))
            self.assertEqual(sam.data['attrs']['data-jobs'], str(self.job.pk))
            self.assertEqual(choices[str(self.other_contact.pk)].data['attrs']['data-companies'], str(self.other.pk))
            self.assertNotIn(str(self.foreign.pk), choices)

    def test_new_forms_do_not_preselect_contacts(self):
        for app in ('tasks', 'activities'):
            response = self.client.get(reverse(f'{app}:create'), {'company': self.other.pk})
            self.assertContains(response, 'data-contact-selection')
            self.assertNotContains(response, '<select name="contacts"')
            self.assertTrue(all(not choice.data['selected'] for choice in response.context['form']['contacts']))

    def test_unchecking_contact_removes_link_without_deleting_contact(self):
        task = Task.objects.create(workspace=self.workspace, assigned_to=self.user, company=self.other, title='Follow up')
        task.contacts.add(self.sam)
        url = reverse('tasks:update', args=[task.pk])
        response = self.client.get(url)
        self.assertTrue(any(choice.data['selected'] for choice in response.context['form']['contacts']))
        response = self.client.post(url, {'title': task.title, 'company': self.other.pk})
        self.assertRedirects(response, task.get_absolute_url())
        self.assertFalse(task.contacts.exists())
        self.assertTrue(Contact.objects.filter(pk=self.sam.pk).exists())
        self.assertTrue(self.job.contacts.filter(pk=self.sam.pk).exists())

    def test_contact_prepopulation_and_invalid_post_preserve_selection(self):
        response = self.client.get(reverse('tasks:create'), {'contact': self.sam.pk})
        selected = [str(choice.data['value']) for choice in response.context['form']['contacts'] if choice.data['selected']]
        self.assertEqual(selected, [str(self.sam.pk)])
        response = self.client.post(reverse('tasks:create'), {'contacts': [self.sam.pk], 'company': self.other.pk})
        self.assertEqual(response.status_code, 200)
        self.assertIn('title', response.context['form'].errors)
        selected = [str(choice.data['value']) for choice in response.context['form']['contacts'] if choice.data['selected']]
        self.assertEqual(selected, [str(self.sam.pk)])


class ContactSelectionJavaScriptTests(SimpleTestCase):
    def test_filtering_switching_company_and_removing_existing_contact(self):
        # Execute the actual script against DOM controls, without browser dependencies.
        runtime = shutil.which('node')
        jsc = Path('/System/Library/Frameworks/JavaScriptCore.framework/Versions/A/Helpers/jsc')
        if not runtime and jsc.is_file():
            runtime = str(jsc)
        if not runtime:
            self.skipTest('Node or JavaScriptCore is needed to exercise form interactions.')
        harness = '''
function assert(value, message) { if (!value) throw new Error(message); }
function control(value) {
  return {value, listeners: {}, addEventListener(event, fn) { this.listeners[event] = fn; }};
}
const companyControl = control('other');
const jobControl = control('');
jobControl.options = [
  {value: ''}, {value: 'samplesoft-job'}, {value: 'othersoft-job'}, {value: 'independent-job'},
];
jobControl.replaceChildren = function(...options) { this.options = options; };
function row(companies, jobs) {
  const input = control('');
  input.checked = false;
  input.dataset = {companies, jobs};
  const hint = {hidden: true};
  return {input, hint, hidden: false, querySelector(selector) { return selector === 'input' ? input : hint; }};
}
const sam = row('samplesoft', 'samplesoft-job');
const alice = row('other', '');
const independent = row('', 'independent-job');
const rows = [sam, alice, independent];
const empty = {hidden: true};
const source = {textContent: JSON.stringify([
  {id: 'samplesoft-job', company: 'samplesoft', applications: []},
  {id: 'independent-job', company: '', applications: []},
  {id: 'othersoft-job', company: 'other', applications: []},
])};
const nodes = {'job-suggestions': source, 'id_job': jobControl, 'id_company': companyControl,
  'existing-applications': {replaceChildren() {}}};
const outreachStage = control('');
function button() {
  const classes = new Set();
  return {classes, classList: {toggle(name, enabled) {
    if (enabled) classes.add(name); else classes.delete(name);
  }}};
}
const saveActivity = button();
const saveFollowUp = button();
Object.assign(nodes, {'id_outreach_stage': outreachStage,
  'save-activity': saveActivity, 'save-follow-up': saveFollowUp});
globalThis.document = {
  getElementById(id) { return nodes[id] || null; },
  querySelectorAll(selector) { return selector === '[data-contact-choice]' ? rows : []; },
  querySelector() { return empty; },
};
'''
        scenarios = '''
assert(saveFollowUp.textContent === 'Save and Create Follow-Up' && saveActivity.classes.has('btn-primary'),
  'Unstaged activities must keep the normal save and follow-up actions');
for (const stage of ['touch_1', 'touch_2', 'touch_3', 'other', '']) {
  outreachStage.value = stage;
  outreachStage.listeners.change();
  const staged = stage.startsWith('touch_');
  assert(saveFollowUp.textContent === (staged ? 'Save and Follow-up Sequence' : 'Save and Create Follow-Up'),
    'Changing the outreach stage must update the follow-up action');
  assert(saveFollowUp.classes.has('btn-primary') === staged && saveActivity.classes.has('btn-primary') !== staged,
    'Outreach activities must prioritize sequence follow-up and restore ordinary save when cleared');
}
assert(sam.hidden && !sam.input.checked, 'Sam must be hidden and unselected for another company');
assert(!alice.hidden, 'Company contact must be offered');
assert(jobControl.options.map(option => option.value).join(',') === ',othersoft-job',
  'Only selected company jobs and the blank option should be offered');
companyControl.value = 'samplesoft';
companyControl.listeners.change();
assert(!sam.hidden && alice.hidden, 'Changing company must refresh contacts');
assert(jobControl.options.map(option => option.value).join(',') === ',samplesoft-job',
  'Switching companies must restore the matching jobs');
jobControl.value = 'samplesoft-job';
jobControl.listeners.change();
assert(jobControl.value === 'samplesoft-job', 'Matching job must remain selected');
sam.input.checked = true;
companyControl.value = 'other';
companyControl.listeners.change();
assert(!sam.hidden && !sam.hint.hidden, 'Existing selection must stay removable and show context');
assert(jobControl.value === '', 'Changing company must clear an incompatible selected job');
sam.input.checked = false;
sam.input.listeners.change();
assert(sam.hidden, 'Unchecking an unrelated contact must remove it from the choices');
companyControl.value = '';
companyControl.listeners.change();
jobControl.value = 'samplesoft-job';
jobControl.listeners.change();
assert(companyControl.value === '', 'Manually cleared company must stay clear');
assert(!sam.hidden && alice.hidden, 'Job-only selection must filter using its company');
jobControl.value = 'independent-job';
jobControl.listeners.change();
assert(!independent.hidden && sam.hidden, 'Companyless job must show its linked contacts');
jobControl.value = '';
jobControl.listeners.change();
assert(rows.every(item => !item.hidden), 'No context must allow standalone contact selection');
assert(jobControl.options.length === 4, 'Clearing company must restore all jobs including companyless jobs');
companyControl.value = 'no-contacts';
companyControl.listeners.change();
assert(!empty.hidden && rows.every(item => item.hidden), 'Empty context needs an explanation');
assert(jobControl.options.length === 1 && jobControl.options[0].value === '',
  'A company without jobs must retain the blank option for company-only records');
'''
        with TemporaryDirectory() as directory:
            script = Path(directory) / 'contact-interactions.js'
            script.write_text(harness + '\n' + (settings.BASE_DIR / 'static/js/relationship-form.js').read_text() + '\n' + scenarios)
            result = subprocess.run([runtime, str(script)], capture_output=True, text=True, timeout=10)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            # Starting with a job must still suggest its company and narrow choices.
            script.write_text(harness.replace("control('other')", "control('')") + '\n'
                + (settings.BASE_DIR / 'static/js/relationship-form.js').read_text() + """
jobControl.value = 'samplesoft-job';
jobControl.listeners.change();
assert(companyControl.value === 'samplesoft', 'Choosing a job should still suggest its company');
assert(jobControl.options.map(option => option.value).join(',') === ',samplesoft-job',
  'Suggested company must narrow jobs without dropping the chosen job');
companyControl.value = '';
companyControl.listeners.change();
assert(jobControl.value === 'samplesoft-job', 'Clearing company must preserve a still valid job');
assert(jobControl.options.length === 4, 'Clearing company must restore all jobs');
""")
            result = subprocess.run([runtime, str(script)], capture_output=True, text=True, timeout=10)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
