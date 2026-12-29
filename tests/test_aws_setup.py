"""The AWS script makes a private bucket and one key that reaches only this installation, and a second paste makes no
second key. A stand-in for the AWS CLI keeps the account in a file; nothing reaches AWS."""
import json
import pathlib
import subprocess
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
SCRIPT = (ROOT / 'extension/Backups/resources/aws-setup.sh').read_text()
ID = '0f8c2f5e-6a1b-4c3d-9e7f-112233445566'
NAME = 'paymenter-backups-' + ID
# Refuses what AWS refuses, and any call or option the script has no reason to make.
AWS = r'''
import json, os, pathlib, sys
store = pathlib.Path(os.environ['FAKE_AWS'])
account = json.loads(store.read_text())
service, call, *words = sys.argv[1:]
profile = account.get('profiles', {}).get(os.environ.get('AWS_PROFILE', 'default'), {})
if (service, call) == ('configure', 'get'):
    assert words == ['region']
    if 'region' not in profile:
        sys.exit(1)
    print(profile['region'])
    sys.exit(0)
if (service, call) == ('iam', 'wait'):
    call += ' ' + words.pop(0)
options = dict(zip(words[::2], words[1::2]))
name = options.pop('--bucket' if service == 's3api' else '--user-name')
options.pop('--output', None)
query = options.pop('--query', None)
found = account['buckets' if service == 's3api' else 'users'].get(name)

def refuse(code):
    operation = ''.join(part.title() for part in call.split('-'))
    error_format = os.environ.get('AWS_CLI_ERROR_FORMAT', profile.get('cli_error_format'))
    if error_format == 'json':
        sys.exit(json.dumps({'Code': code, 'Operation': operation, 'Message': 'Fixture refusal'}))
    lead = 'aws: [ERROR]: ' if account.get('cli_error_prefix') else '\n'
    retry = ' (reached max retries: 0)' if account.get('retry_note') else ''
    sys.exit(f'{lead}An error occurred ({code}) when calling the {operation} operation{retry}: Fixture refusal')

if call in account.get('refused', []): refuse('403' if call == 'head-bucket' else 'AccessDenied')
if call == 'get-user' and 'get_user_error' in account:
    sys.exit(account['get_user_error'])
if call in ('create-bucket', 'create-user'):
    if found is not None: refuse('AlreadyExists')
elif found is None:
    refuse('404' if call == 'head-bucket' else 'NoSuchEntity')
if call == 'create-bucket':
    region = os.environ['AWS_REGION']
    assert os.environ.get('AWS_DEFAULT_REGION', region) == region
    if options.pop('--create-bucket-configuration', None) != (None if region == 'us-east-1' else 'LocationConstraint=' + region):
        refuse('IllegalLocationConstraintException')
    account['buckets'][name] = {'region': region}
elif call == 'head-bucket':
    assert query == 'BucketRegion'
    print(found['region'])
elif call == 'put-public-access-block':
    found['public_access_block'] = options.pop('--public-access-block-configuration')
elif call == 'put-bucket-versioning':
    found['versioning'] = options.pop('--versioning-configuration')
elif call == 'get-bucket-lifecycle-configuration':
    if 'lifecycle' not in found: refuse('NoSuchLifecycleConfiguration')
elif call == 'put-bucket-lifecycle-configuration':
    found['lifecycle'] = json.loads(options.pop('--lifecycle-configuration'))
elif call == 'create-user':
    account['users'][name] = {'policies': {}, 'keys': 0}
elif call == 'put-user-policy':
    found['policies'][options.pop('--policy-name')] = json.loads(options.pop('--policy-document'))
elif call == 'list-access-keys':
    assert query == 'length(AccessKeyMetadata)'
    print(found['keys'])
elif call == 'create-access-key':
    assert query == 'AccessKey.[AccessKeyId,SecretAccessKey]'
    failure = account.get('key_failure')
    attempts = int(os.environ.get('AWS_MAX_ATTEMPTS', '3'))
    if failure == 'lost response':
        found['keys'] += min(attempts, 2)
        store.write_text(json.dumps(account))
        if attempts == 1:
            sys.exit('Read timeout while creating key')
    else:
        found['keys'] += 1
    print('FAKE-KEY-ID\tNone' if failure == 'empty secret' else 'FAKE-KEY-ID\tFAKE+SECRET/KEY')
elif call not in ('get-user', 'wait user-exists'):
    refuse('unexpected ' + call)
if options: refuse('unexpected ' + ' '.join(options))
store.write_text(json.dumps(account))
'''


class AwsSetupTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='backups-aws-setup-')
        self.addCleanup(temporary.cleanup)
        self.base = pathlib.Path(temporary.name)
        command = self.base / 'aws'
        command.write_text('#!' + sys.executable + '\n' + AWS)
        command.chmod(0o700)
        self.store = self.base / 'account.json'
        self.write({'buckets': {}, 'users': {}})

    def write(self, account): self.store.write_text(json.dumps(account))

    def account(self): return json.loads(self.store.read_text())

    def paste(self, script=SCRIPT.replace('INSTALLATION_ID', ID, 1), region='us-west-2', **aws_environment):
        environment = {'PATH': str(self.base) + ':/usr/bin:/bin', 'FAKE_AWS': str(self.store), **aws_environment}
        if region is not None:
            environment['AWS_REGION'] = region
        return subprocess.run(['bash'], input=script, env=environment, capture_output=True, text=True, timeout=60)

    def test_a_paste_makes_a_private_bucket_and_a_key_for_this_installation_only(self):
        for region in ('us-west-2', 'us-east-1'):
            with self.subTest(region=region):
                self.write({'buckets': {}, 'users': {}, 'cli_error_prefix': region == 'us-east-1'})
                result = self.paste(region=region)
                self.assertEqual((result.returncode, result.stderr), (0, ''))
                account = self.account()
                self.assertEqual(account['buckets'], {NAME: {
                    'region': region,
                    'public_access_block': 'BlockPublicAcls=true,IgnorePublicAcls=true,BlockPublicPolicy=true,RestrictPublicBuckets=true',
                    'versioning': 'Status=Enabled',
                    'lifecycle': {'Rules': [{'ID': 'old-versions', 'Status': 'Enabled', 'Filter': {'Prefix': ''},
                                             'NoncurrentVersionExpiration': {'NoncurrentDays': 30},
                                             'AbortIncompleteMultipartUpload': {'DaysAfterInitiation': 7}}]}}})
                self.assertEqual(account['users'], {NAME: {'keys': 1, 'policies': {'Backups': {
                    'Version': '2012-10-17', 'Statement': [
                        {'Effect': 'Allow', 'Action': 's3:ListBucket', 'Resource': 'arn:aws:s3:::' + NAME},
                        {'Effect': 'Allow', 'Action': ['s3:GetObject', 's3:PutObject', 's3:AbortMultipartUpload', 's3:DeleteObject'],
                         'Resource': 'arn:aws:s3:::' + NAME + '/*'}]}}}})
                for value in (region, NAME, 'FAKE-KEY-ID', 'FAKE+SECRET/KEY'):
                    self.assertEqual(result.stdout.split().count(value), 1, value)

    def test_a_second_paste_keeps_the_key_and_the_owners_cleanup_rules(self):
        self.paste()
        account = self.account()
        account['buckets'][NAME]['lifecycle'] = {'Rules': ['set by the owner']}
        self.write(account)
        # CloudShell may be open in another region by now.
        result = self.paste(region='eu-central-1')
        self.assertEqual((result.returncode, result.stderr), (0, ''))
        self.assertEqual(self.account(), account)
        self.assertIn('us-west-2', result.stdout.split())
        self.assertNotIn('eu-central-1', result.stdout)

    def test_a_refused_step_stops_before_a_key_exists_and_the_next_paste_finishes(self):
        self.write({'buckets': {}, 'users': {}, 'refused': ['put-user-policy']})
        result = self.paste()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('AccessDenied', result.stderr)
        account = self.account()
        self.assertEqual(account['users'][NAME]['keys'], 0)
        self.write(dict(account, refused=[]))
        self.assertIn('FAKE+SECRET/KEY', self.paste().stdout)

    def test_an_answer_that_does_not_say_missing_changes_nothing(self):
        self.paste()
        account = self.account()
        account['buckets'][NAME]['lifecycle'] = {'Rules': ['set by the owner']}
        for call, code in (('head-bucket', '403'), ('get-bucket-lifecycle-configuration', 'AccessDenied')):
            with self.subTest(call=call):
                refused = dict(account, refused=[call])
                self.write(refused)
                result = self.paste()
                self.assertNotEqual(result.returncode, 0)
                self.assertIn('(' + code + ')', result.stderr)
                self.assertEqual(self.account(), refused)

    def test_an_unknown_user_lookup_error_is_reported_without_creating_a_user_or_key(self):
        for diagnostic in (
            'Unable to locate credentials. You can configure credentials by running "aws configure".',
            'An error occurred (AccessDenied) when calling the GetUser operation: Inspect the (NoSuchEntity) policy.',
        ):
            with self.subTest(diagnostic=diagnostic):
                self.write({'buckets': {}, 'users': {}, 'get_user_error': diagnostic})
                result = self.paste()
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(result.stderr.strip(), diagnostic)
                self.assertEqual(self.account()['users'], {})
                self.assertNotIn('FAKE+SECRET/KEY', result.stdout)

    def test_an_unconfirmed_key_create_stops_after_one_attempt_and_explains_recovery(self):
        for failure, keys in (('lost response', 1), ('empty secret', 1), ('denied', 0)):
            with self.subTest(failure=failure):
                refused = ['create-access-key'] if failure == 'denied' else []
                self.write({'buckets': {}, 'users': {}, 'key_failure': failure, 'refused': refused})
                result = self.paste(AWS_MAX_ATTEMPTS='4')
                self.assertEqual(self.account()['users'][NAME]['keys'], keys)
                self.assertNotEqual(result.returncode, 0)
                if failure == 'lost response':
                    self.assertIn('Read timeout while creating key', result.stderr)
                self.assertIn('IAM > Users > ' + NAME, result.stderr)
                self.assertRegex(result.stderr, r'(?is)key created just now.*delete it before.*paste')
                self.assertNotIn('Fix the error above, then paste this again', result.stdout + result.stderr)
                self.assertNotIn('FAKE-KEY-ID', result.stdout + result.stderr)
                self.assertNotIn('FAKE+SECRET/KEY', result.stdout + result.stderr)

    def test_lookup_errors_use_a_known_format_and_accept_a_retry_note(self):
        for settings in ({}, {'AWS_CLI_ERROR_FORMAT': 'json'}):
            with self.subTest(settings=settings):
                self.write({'buckets': {}, 'users': {}, 'retry_note': True,
                            'profiles': {'backup': {'cli_error_format': 'json'}}})
                result = self.paste(AWS_PROFILE='backup', **settings)
                self.assertEqual((result.returncode, result.stderr), (0, ''))
                self.assertEqual(self.account()['users'][NAME]['keys'], 1)

    def test_region_uses_environment_then_the_selected_profile_then_the_default(self):
        for region, default, profile, expected in (
            ('eu-west-1', 'us-west-2', 'eu-central-1', 'eu-west-1'),
            (None, 'us-west-2', 'eu-central-1', 'us-west-2'),
            (None, None, 'eu-central-1', 'eu-central-1'),
            (None, None, None, 'us-east-1'),
        ):
            with self.subTest(region=region, default=default, profile=profile):
                self.write({'buckets': {}, 'users': {}, 'profiles': {
                    'default': {'region': 'ap-southeast-1'}, 'backup': {'region': profile} if profile else {},
                }})
                settings = {'AWS_DEFAULT_REGION': default} if default else {}
                result = self.paste(region=region, AWS_PROFILE='backup', **settings)
                self.assertEqual((result.returncode, result.stderr), (0, ''))
                self.assertEqual(self.account()['buckets'][NAME]['region'], expected)

    def test_without_an_installation_id_nothing_is_made(self):
        result = self.paste(SCRIPT)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('INSTALLATION_ID', result.stdout)
        self.assertEqual(self.account(), {'buckets': {}, 'users': {}})

    def test_the_storage_guide_holds_the_same_script(self):
        self.assertIn('```sh\n' + SCRIPT + '```\n', (ROOT / 'docs/STORAGE.md').read_text())


if __name__ == '__main__':
    unittest.main()
