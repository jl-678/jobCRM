"""Create a separate demo account filled with made-up job-search records."""
import secrets
from datetime import datetime, time, timedelta

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from activities.models import Activity
from api.models import ApiWriteAudit
from companies.models import Company
from contacts.models import Contact, SavedContact
from jobs.models import JobContact, JobOpportunity, SavedJob
from outbound_email.models import OutboundEmail
from outbound_email.services import create_draft
from outreach.models import OutreachFollowUp, OutreachSequence
from outreach.services import ensure_sequences
from tasks.models import Task

# Marks the workspace as disposable. --replace refuses to touch any other workspace.
DEMO_WORKSPACE = 'Demo workspace (made-up data)'

COMPANIES = {
    'quillfern': ('Quillfern Software', 'Software', 'Makes scheduling tools for clinics. Small team, growing fast.'),
    'bramblewick': ('Bramblewick Data', 'Data and analytics', 'Reporting tools for retailers.'),
    'mossgate': ('Mossgate Cloud', 'Cloud infrastructure', 'Hosting for regulated industries.'),
    'copperwren': ('Copperwren Energy', 'Energy', 'Home battery systems. Building a training program for installers.'),
    'tidewhistle': ('Tidewhistle Logistics', 'Logistics', 'Regional freight and warehousing.'),
    'lanternfold': ('Lanternfold Talent', 'Recruiting', 'Agency. Works with several operations teams.'),
}

# key: first, last, company, title, relationship, notes
CONTACTS = {
    'priya': ('Priya', 'Sandoval', 'quillfern', 'VP, Customer Experience', 'hiring_manager', 'Direct and well prepared. Cares about onboarding time.'),
    'marcus': ('Marcus', 'Ellery', 'quillfern', 'Senior Engineer', 'former_colleague', 'We worked together years ago. Offered to introduce me to Priya.'),
    'dana': ('Dana', 'Whitlock', 'bramblewick', 'Director of Onboarding', 'cold_outreach', 'No shared connections. Spoke on a webinar about first-week activation.'),
    'theo': ('Theo', 'Varga', 'mossgate', 'Head of Renewals', 'hiring_manager', 'Replies quickly, usually in the morning.'),
    'ines': ('Ines', 'Calloway', 'copperwren', 'Operations Lead', 'referral', 'Met through a volunteer project. Knows the education team.'),
    'jordan': ('Jordan', 'Pike', 'lanternfold', 'Senior Recruiter', 'recruiter', 'Recruiting for Tidewhistle. Prefers phone calls.'),
    'renee': ('Renee', 'Okafor', None, 'Independent consultant', 'personal_contact', 'Great sounding board. We try to talk every few weeks.'),
    'sam': ('Sam', 'Lindqvist', None, 'Customer Success Director', 'former_colleague', 'Used to share a team. Always knows who is hiring.'),
}

# key: company, title, location, remote, pay, status, interest, plan, networking, days since found, days since applied, notes
JOBS = {
    'lead': ('quillfern', 'Customer Success Lead', 'Remote', 'remote', (118000, 136000), 'interviewing', 'high', 'warm_intro_first', 'engaged', 24, 18,
             'Second interview is with the wider team. They want a 90-day plan.'),
    'onboarding': ('bramblewick', 'Customer Onboarding Manager', 'Columbus, OH', 'hybrid', (105000, 122000), 'applied', 'high', 'full_sequence', 'cold', 12, 10,
                   'Strong fit. No connection there, so running the full sequence.'),
    'renewals': ('mossgate', 'Renewals Program Manager', 'Remote', 'remote', (110000, 128000), 'applied', 'medium', 'full_sequence', 'engaged', 16, 14,
                 'Theo wrote back. Waiting on a time to talk.'),
    'education': ('copperwren', 'Head of Customer Education', 'Denver, CO', 'hybrid', (130000, 150000), 'identified', 'high', 'warm_intro_first', 'warm_connection', 6, None,
                  'Not applying until Ines has made the introduction.'),
    'support': ('tidewhistle', 'Support Operations Manager', 'Savannah, GA', 'onsite', None, 'identified', 'medium', 'qualify_first', 'not_assessed', 4, None,
                'No pay range posted. Ask Jordan before spending more time.'),
    'programs': ('copperwren', 'Customer Programs Analyst', 'Denver, CO', 'hybrid', (82000, 95000), 'applied', 'low', 'apply_only', 'not_assessed', 27, 26,
                 'More junior than I want. Applied without outreach.'),
    'accounts': ('tidewhistle', 'Regional Account Manager', 'Savannah, GA', 'onsite', (90000, 104000), 'on_hold', 'low', 'not_set', 'cold', 30, 28,
                 'Hiring paused until next quarter.'),
    'implementation': ('quillfern', 'Implementation Specialist', 'Remote', 'remote', (78000, 90000), 'closed', 'low', 'apply_only', 'not_assessed', 35, 33,
                       'Filled internally.'),
}

DESCRIPTIONS = {
    'lead': 'Lead a team of four that helps clinics get started and stay successful. Own onboarding, renewals risk and customer feedback.',
    'onboarding': 'Guide new retail customers from contract to first report. Improve the first 30 days and cut time to value.',
    'renewals': 'Run the renewals calendar, spot accounts at risk early, and work with sales and support to keep them.',
    'education': 'Build a training program for installers and homeowners, from course design to certification.',
    'support': 'Manage tools, schedules and reporting for a support team spread over three warehouses.',
    'programs': 'Track customer program results and prepare monthly reports.',
}

LINKS = [
    ('lead', 'priya', 'hiring_manager'), ('lead', 'marcus', 'referral'), ('onboarding', 'dana', 'hiring_manager'),
    ('renewals', 'theo', 'hiring_manager'), ('education', 'ines', 'internal_contact'), ('support', 'jordan', 'recruiter'),
]

# days ago, hour, type, direction, networking type, stage, job, contact, subject, notes
ACTIVITIES = [
    (33, 9, 'application_submitted', 'outbound', 'job_follow_up', '', 'implementation', None, 'Applied on the company site', ''),
    (28, 10, 'application_submitted', 'outbound', 'job_follow_up', '', 'accounts', None, 'Applied on the company site', ''),
    (26, 11, 'application_submitted', 'outbound', 'job_follow_up', '', 'programs', None, 'Applied on the company site', ''),
    (23, 9, 'text', 'outbound', 'job_networking', '', 'lead', 'marcus', 'Asked Marcus about Quillfern', 'Hi Marcus! I saw Quillfern is hiring a Customer Success Lead. Do you know the team?'),
    (22, 13, 'text', 'inbound', 'job_networking', '', 'lead', 'marcus', 'Marcus offered an introduction', 'Yes! Priya runs it and she is great. Want me to connect you?'),
    (20, 15, 'introduction', 'inbound', 'job_networking', '', 'lead', 'marcus', 'Marcus introduced me to Priya', 'Priya, meet Casey. Casey rebuilt onboarding on our old team and cut setup time in half.'),
    (18, 16, 'application_submitted', 'outbound', 'job_follow_up', '', 'lead', None, 'Applied after the introduction', ''),
    (15, 14, 'pre_screen', 'inbound', 'job_follow_up', '', 'lead', 'priya', 'First call with Priya', 'Biggest problem is the first 30 days. Asked how I would measure it. Follow up with an example.'),
    (14, 10, 'application_submitted', 'outbound', 'job_follow_up', '', 'renewals', None, 'Applied on the company site', ''),
    (14, 11, 'linkedin_message', 'outbound', 'hiring_team_outreach', 'touch_1', 'renewals', 'theo', 'Introduction to Theo', 'Hi Theo, I applied for the Renewals Program Manager role. Your post on early renewal signals matched what I saw in my last team.'),
    (10, 9, 'application_submitted', 'outbound', 'job_follow_up', '', 'onboarding', None, 'Applied on the company site', ''),
    (8, 10, 'linkedin_message', 'outbound', 'hiring_team_outreach', 'touch_1', 'onboarding', 'dana', 'Introduction to Dana', 'Hi Dana, I applied for the Customer Onboarding Manager role. Your webinar point about first-week activation stuck with me.'),
    (7, 9, 'email', 'outbound', 'hiring_team_outreach', 'touch_2', 'renewals', 'theo', 'Follow-up to Theo', 'Hi Theo, following up on my note. Happy to share how we spotted at-risk renewals 60 days sooner.'),
    (7, 11, 'interview', 'inbound', 'job_follow_up', '', 'lead', 'priya', 'First interview with Priya', 'Went well. Next step is the wider team. She asked for a short 90-day plan.'),
    (6, 15, 'phone_call', 'outbound', 'general_networking', '', None, 'renee', 'Caught up with Renee', 'She suggested leading with the onboarding story. Talk again after the next interview.'),
    (4, 8, 'email', 'inbound', 'hiring_team_outreach', '', 'renewals', 'theo', 'Theo replied', 'Thanks, Casey. I would like to hear more about that. Are you free next week?'),
    (3, 12, 'phone_call', 'outbound', 'job_networking', '', 'education', 'ines', 'Asked Ines about Copperwren', 'She knows the head of education and will introduce me. Send her two sentences she can forward.'),
    (2, 16, 'phone_call', 'inbound', 'job_follow_up', '', 'support', 'jordan', 'Jordan called about Tidewhistle', 'Onsite four days a week. Did not have the pay range and will check.'),
]

# due in days (None = unscheduled), priority, type, job, contact, title, description
TASKS = [
    (-2, 'high', 'job_networking', 'education', 'ines', 'Send Ines two sentences to forward', 'She offered to introduce me. Keep it short.'),
    (0, 'high', 'job_follow_up', 'lead', 'priya', 'Finish the 90-day plan for Quillfern', 'One page. Lead with the first 30 days.'),
    (0, 'medium', 'job_follow_up', 'renewals', 'theo', 'Send Theo three times to talk', 'He asked about next week.'),
    (1, 'medium', 'job_follow_up', 'support', 'jordan', 'Ask Jordan for the pay range', 'Decide whether to apply after this.'),
    (2, 'high', 'job_follow_up', 'lead', 'priya', 'Interview with the Quillfern team', 'Bring the 90-day plan.'),
    (4, 'low', 'general_networking', None, 'renee', 'Call Renee after the interview', ''),
    (None, 'low', 'general_networking', None, 'sam', 'Catch up with Sam', 'It has been a while. No agenda.'),
]


class Command(BaseCommand):
    help = 'Create a separate demo account with made-up jobs, people and conversations.'

    def add_arguments(self, parser):
        parser.add_argument('--username', default='demo')
        parser.add_argument('--password', help='Default: a random password, printed once.')
        parser.add_argument('--replace', action='store_true', help='Delete and rebuild an existing demo account.')

    def handle(self, *args, **options):
        username = options['username']
        password = options['password'] or secrets.token_urlsafe(12)
        with transaction.atomic():
            existing = get_user_model().objects.filter(username=username).first()
            if existing:
                self.remove(existing, options['replace'])
            self.build(username, password)
        self.stdout.write(self.style.SUCCESS('Demo account ready. Every person and company in it is made up.'))
        self.stdout.write(f'Username: {username}')
        if not options['password']:
            self.stdout.write(f'Password: {password}')

    def remove(self, user, replace):
        membership = user.memberships.select_related('workspace').first()
        workspace = membership.workspace if membership else None
        if workspace is None or workspace.name != DEMO_WORKSPACE or user.is_superuser or workspace.memberships.count() != 1:
            raise CommandError(f'"{user.username}" is not a demo account. Nothing was changed. Choose another --username.')
        if not replace:
            raise CommandError('The demo account already exists. Use --replace to rebuild it.')
        for model in (ApiWriteAudit, OutboundEmail, Activity, Task, JobOpportunity):
            model.objects.filter(workspace=workspace).delete()
        user.delete()
        workspace.delete()

    def build(self, username, password):
        self.now = timezone.localtime()
        user = get_user_model().objects.create_user(username, password=password, first_name='Casey', last_name='Example')
        workspace = user.memberships.get().workspace
        workspace.name = DEMO_WORKSPACE
        workspace.save(update_fields=['name'])
        self.user, self.workspace = user, workspace

        companies = {key: self.add(Company, name=name, industry=industry, notes=notes, website=f'https://{key}.example')
                     for key, (name, industry, notes) in COMPANIES.items()}
        contacts = {}
        for key, (first, last, company, title, relationship, notes) in CONTACTS.items():
            domain = f'{company}.example' if company else 'example.com'
            contacts[key] = self.add(Contact, first_name=first, last_name=last, company=companies.get(company), job_title=title,
                                     relationship_type=relationship, email=f'{key}@{domain}', notes=notes)
        jobs = {}
        for key, (company, title, location, remote, pay, status, interest, plan, networking, found, applied, notes) in JOBS.items():
            low, high = pay or (None, None)
            jobs[key] = self.add(
                JobOpportunity, company=companies[company], title=title, location=location, remote_type=remote,
                salary_min=low, salary_max=high, status=status, interest=interest, outreach_plan=plan,
                networking_status=networking, notes=notes, job_description=DESCRIPTIONS.get(key, ''), job_url=f'https://{company}.example/careers/{key}',
                date_discovered=self.when(found).date(), date_applied=self.when(applied).date() if applied else None)
        for job, contact, role in LINKS:
            JobContact.objects.create(job=jobs[job], contact=contacts[contact], role=role)

        for days, hour, kind, direction, purpose, stage, job, contact, subject, notes in ACTIVITIES:
            activity = self.add(Activity, activity_type=kind, direction=direction, networking_type=purpose, outreach_stage=stage,
                                job=jobs.get(job), company=self.company_for(jobs.get(job), contacts.get(contact)),
                                occurred_at=self.when(days, hour), subject=subject, notes=notes, created_by=user)
            if contact:
                activity.contacts.add(contacts[contact])
            ensure_sequences(activity)

        for due, priority, kind, job, contact, title, description in TASKS:
            self.add_task(due, priority, kind, jobs.get(job), contacts[contact], title, description)

        # Theo replied, so his sequence stops suggesting follow-ups. Dana's next touch is due today.
        OutreachSequence.objects.filter(workspace=workspace, contact=contacts['theo']).update(
            status='responded', status_note='Replied and asked for a time to talk.', updated_by=user)
        touch = self.add_task(0, 'medium', 'hiring_team_outreach', jobs['onboarding'], contacts['dana'], 'Touch 2: follow up with Dana',
                              'She has not replied to the introduction.')
        OutreachFollowUp.objects.create(stage='touch_2', task=touch,
                                        sequence=OutreachSequence.objects.get(workspace=workspace, contact=contacts['dana']))
        create_draft(user=user, workspace=workspace, contact=contacts['dana'], data={
            'job': jobs['onboarding'], 'completed_task': touch, 'outreach_stage': 'touch_2',
            'subject': 'Following up on the onboarding role',
            'body': 'Hi Dana,\n\nI sent a note last week about the Customer Onboarding Manager role. One idea from my last team: we '
                    'moved setup help to day one instead of day five, and far fewer customers stalled.\n\nWould a short call be useful?'})

        # Backdate records so inactivity warnings behave as they would in real use.
        for key, spec in JOBS.items():
            JobOpportunity.objects.filter(pk=jobs[key].pk).update(created_at=self.when(spec[9]))

        for company, title, interest, notes in (
                ('Quillfern Software', 'Customer Operations Manager', 'medium', 'Same team as the lead role. Wait for that decision first.'),
                ('Mossgate Cloud', 'Customer Marketing Manager', 'low', 'Interesting company, probably the wrong job.'),
                ('Bramblewick Data', 'Director of Customer Success', 'high', 'A stretch. Worth a closer look this week.')):
            slug = title.lower().replace(' ', '-')
            self.add(SavedJob, company_name=company, job_title=title, interest=interest, notes=notes,
                     url=f'https://{company.split()[0].lower()}.example/careers/{slug}')
        for first, last, company, title, interest, notes in (
                ('Helena', 'Brandt', 'Copperwren Energy', 'Program Director', 'high', 'Gave me good advice years ago. We lost touch.'),
                ('Omar', 'Tennant', '', 'Startup advisor', 'medium', 'Met at a meetup. Said to reach out any time.'),
                ('Lucia', 'Marsh', 'Tidewhistle Logistics', 'Warehouse Systems Lead', 'medium', 'Could tell me what the support team is really like.')):
            self.add(SavedContact, first_name=first, last_name=last, company_name=company, job_title=title, interest=interest, notes=notes)

    def add(self, model, **values):
        record = model(workspace=self.workspace, **values)
        if model is SavedJob:
            record.url_key = record.url  # save() recalculates this; validation needs a value.
        record.full_clean()
        record.save()
        return record

    def add_task(self, due, priority, kind, job, contact, title, description):
        task = self.add(Task, title=title, description=description, priority=priority, task_type=kind, job=job,
                        company=self.company_for(job, contact), assigned_to=self.user, reminder_mode='off',
                        due_date=self.due(due))
        task.contacts.add(contact)
        return task

    @staticmethod
    def company_for(job, contact):
        return job.company if job else contact.company if contact else None

    def due(self, days):
        """Overdue and today stay exact; later dates move past the weekend."""
        if days is None:
            return None
        day = self.now.date() + timedelta(days=days)
        while days > 0 and day.weekday() > 4:
            day += timedelta(days=1)
        return day

    def when(self, days_ago, hour=9):
        """A weekday morning or afternoon about this many days ago."""
        day = self.now.date() - timedelta(days=days_ago)
        while day.weekday() > 4:
            day -= timedelta(days=1)
        return timezone.make_aware(datetime.combine(day, time(hour)))
