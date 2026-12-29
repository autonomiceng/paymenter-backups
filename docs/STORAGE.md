# Set up a private backup bucket

| Provider | If the server key is stolen, can I recover backups? |
| --- | --- |
| AWS S3 | Owners can recover hidden or overwritten copies for 30 days. |
| Cloudflare R2 | No version history. |
| Backblaze B2 | Assume no. A key with `deleteFiles` can erase versions. |
| Google Cloud Storage | Yes, for seven days after deletion. |

These recovery windows assume the settings below. **We tested only on a local S3
server.** Keep another copy beyond the server key’s reach.

1. [Save local settings](INSTALL.md#data-folder-and-first-save) once. Leave schedules off.
2. Open **System → Backups → Settings → S3**. Turn on **Upload to S3**. Keep
   `paymenter` in **Folder in bucket** and **Session token** empty. Leave this tab open.
3. Use one private bucket per installation. The AWS script names it for you. Elsewhere,
   choose a unique name using lowercase letters, digits and hyphens. Enter it separately
   from the endpoint. Open your provider’s console in another tab.

[AWS S3](#aws-s3) · [Cloudflare R2](#cloudflare-r2) · [Backblaze B2](#backblaze-b2) · [Google Cloud Storage](#google-cloud-storage)

## AWS S3

1. In the AWS console, choose the region for your bucket and open
   [CloudShell](https://console.aws.amazon.com/cloudshell/home). Your AWS sign-in must be
   allowed to create buckets and IAM users.
2. In **Backups → Settings → S3**, choose **Set up in AWS**, copy the script and paste it
   into CloudShell. To use the copy below, replace `INSTALLATION_ID` with the ID from
   **Backups → Help → Command line**.

```sh
bash -euo pipefail <<'EOF'
ID=INSTALLATION_ID

if [[ ! $ID =~ ^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$ ]]; then
  echo "Replace INSTALLATION_ID with your installation ID, then paste this again."
  exit 1
fi
trap 'echo "Stopped. Fix the error above, then paste this again."' ERR
export AWS_PAGER=""
REGION=${AWS_REGION:-${AWS_DEFAULT_REGION:-}}
if [[ -z $REGION ]]; then
  REGION=$(aws configure get region) || [[ $? == 1 ]]
fi
export AWS_REGION="${REGION:-us-east-1}" AWS_DEFAULT_REGION="${REGION:-us-east-1}"
NAME=paymenter-backups-$ID
AWS_ERROR='^[[:space:]]*(aws: \[ERROR\]: )?An error occurred '

if ANSWER=$(AWS_CLI_ERROR_FORMAT=legacy aws s3api head-bucket --bucket "$NAME" --query BucketRegion --output text 2>&1); then
  AWS_REGION=$ANSWER AWS_DEFAULT_REGION=$ANSWER
  echo "Bucket already exists."
elif [[ $ANSWER =~ $AWS_ERROR"(404) when calling the HeadBucket operation" ]]; then
  LOCATION=()
  if [ "$AWS_REGION" != us-east-1 ]; then
    LOCATION=(--create-bucket-configuration "LocationConstraint=$AWS_REGION")
  fi
  aws s3api create-bucket --bucket "$NAME" "${LOCATION[@]}" >/dev/null
  echo "Bucket created."
else
  printf '%s\n' "$ANSWER" >&2
  false
fi
aws s3api put-public-access-block --bucket "$NAME" --public-access-block-configuration \
  BlockPublicAcls=true,IgnorePublicAcls=true,BlockPublicPolicy=true,RestrictPublicBuckets=true
aws s3api put-bucket-versioning --bucket "$NAME" --versioning-configuration Status=Enabled
if ANSWER=$(AWS_CLI_ERROR_FORMAT=legacy aws s3api get-bucket-lifecycle-configuration --bucket "$NAME" 2>&1); then
  echo "Lifecycle rules already exist. Not changed."
elif [[ $ANSWER =~ $AWS_ERROR"(NoSuchLifecycleConfiguration) when calling the GetBucketLifecycleConfiguration operation" ]]; then
  aws s3api put-bucket-lifecycle-configuration --bucket "$NAME" --lifecycle-configuration '{
    "Rules": [{
      "ID": "old-versions", "Status": "Enabled", "Filter": {"Prefix": ""},
      "NoncurrentVersionExpiration": {"NoncurrentDays": 30},
      "AbortIncompleteMultipartUpload": {"DaysAfterInitiation": 7}
    }]
  }' >/dev/null
else
  printf '%s\n' "$ANSWER" >&2
  false
fi

if ANSWER=$(AWS_CLI_ERROR_FORMAT=legacy aws iam get-user --user-name "$NAME" 2>&1); then
  echo "User already exists."
elif [[ $ANSWER =~ $AWS_ERROR"(NoSuchEntity) when calling the GetUser operation" ]]; then
  aws iam create-user --user-name "$NAME" >/dev/null
  aws iam wait user-exists --user-name "$NAME"
  echo "User created."
else
  printf '%s\n' "$ANSWER" >&2
  false
fi
aws iam put-user-policy --user-name "$NAME" --policy-name Backups --policy-document '{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Effect": "Allow",
      "Action": "s3:ListBucket",
      "Resource": "arn:aws:s3:::'"$NAME"'"
    },
    {
      "Effect": "Allow",
      "Action": ["s3:GetObject", "s3:PutObject", "s3:AbortMultipartUpload", "s3:DeleteObject"],
      "Resource": "arn:aws:s3:::'"$NAME"'/*"
    }
  ]
}'

echo
echo "Region:             $AWS_REGION"
echo "Bucket:             $NAME"
KEYS=$(aws iam list-access-keys --user-name "$NAME" --query 'length(AccessKeyMetadata)' --output text)
if [ "$KEYS" = 0 ]; then
  if ! KEY=$(AWS_MAX_ATTEMPTS=1 aws iam create-access-key --user-name "$NAME" \
    --query 'AccessKey.[AccessKeyId,SecretAccessKey]' --output text) ||
    ! read -r KEY_ID SECRET EXTRA <<<"$KEY" ||
    [[ -z $KEY_ID || -z $SECRET || -n $EXTRA || $KEY_ID == None || $SECRET == None ]]; then
    echo "Stopped. Check IAM > Users > $NAME > Security credentials for a key created just now." >&2
    echo "Allow time for it to appear. If you find one, delete it before you paste this again." >&2
    exit 1
  fi
  echo "Access key ID:      $KEY_ID"
  echo "Secret access key:  $SECRET"
else
  echo "This user already has an access key, so no new one was made."
  echo "If you lost its secret, delete the key under IAM > Users > $NAME, then paste this again."
fi
echo "If the bucket is new, wait 15 minutes before you test storage."
EOF
```

3. Enter the region, bucket name, access key ID and secret that it prints. Leave
   **Endpoint** blank and path-style addressing off. AWS advises
   [waiting 15 minutes](https://docs.aws.amazon.com/AmazonS3/latest/userguide/manage-versioning-examples.html)
   after versioning is turned on. Then continue to [Test storage](#test-storage).

The script makes a private bucket with versioning. Hidden and overwritten copies are
deleted after 30 days, and unfinished uploads after 7. AWS
[encrypts new buckets](https://docs.aws.amazon.com/AmazonS3/latest/userguide/default-bucket-encryption.html)
by default. Pasting the script again keeps the bucket, its lifecycle rules and the
access key.

Each installation gets its own bucket, user and key. The key can list, read and change
files only in that bucket. It cannot erase specific versions or change bucket policy,
versioning or lifecycle rules.

## Cloudflare R2

1. **R2 Object Storage → Overview → Create bucket**. Name it and leave the
   location selector as is for automatic placement. Choose **Create bucket**.
   Keep public access off, including custom domains and `r2.dev`.
2. R2 has no version history. A stolen key can erase every copy. Leave
   [bucket locks](https://developers.cloudflare.com/r2/buckets/bucket-locks/) off
   the backup folder. A lock blocks deletion of the test file, cleanup of old
   copies and replacement of `lastmanifest.json` on later uploads.
3. **Overview → Account Details → API Tokens → Manage → Create Account API token**.
   Select **Object Read & Write**, limit access to this bucket and create the token.
4. In **Backups → Settings → S3**, enter the access key ID, secret and bucket name.
   Use the S3 endpoint shown with the keys (usually `https://ACCOUNT_ID.r2.cloudflarestorage.com`)
   and region `auto`. Turn on path-style addressing. Continue to [Test storage](#test-storage).

## Backblaze B2

1. **B2 Cloud Storage → Buckets → Create a Bucket**. Name it, select **Private**
   and choose **Create a Bucket**. Copy **Endpoint**.
2. **Lifecycle Settings → Keep prior versions**. Enter **30 days** and save.
   B2 keeps versions by default. Backups hides files by deleting them by name.
   A key with [deleteFiles](https://www.backblaze.com/docs/cloud-storage-s3-compatible-app-keys)
   can permanently erase those versions sooner.
3. **Application Keys → Add a New Application Key**. Name it, allow only this bucket
   and select **Read and Write**. Leave listing all bucket names off. Choose **Create New Key**.
4. In **Backups → Settings → S3**, enter the bucket name, `keyID` as the access key ID
   and `applicationKey` as the secret. Use `https://s3.REGION.backblazeb2.com` with the
   region from your endpoint (e.g. `us-west-004`). Enter that code in **Region**.
   Turn on path-style addressing. Continue to [Test storage](#test-storage).

## Google Cloud Storage

Check that your organization allows [HMAC keys for service accounts](https://docs.cloud.google.com/storage/docs/authentication/managing-hmackeys).
If your administrator can’t allow them, choose another provider.

1. **Cloud Storage → Buckets → Create**. Name it and choose a location. Select
   **Prevent public access** and **Uniform** access. Set **Soft delete** to
   **7 days** and choose **Create**.
2. Open the bucket → **Protection → Object versioning**. Click the status, enable
   versioning, skip suggested rules and confirm. Under **Lifecycle → Add a rule →
   Delete object → Continue**, set **Days since becoming noncurrent** to **30**.
   Choose **Continue → Create**. Keep live copies.
3. **IAM & Admin → Service Accounts → Create service account**. Name it, skip project
   roles and choose **Done**. Copy its email. Open the bucket → **Permissions →
   Grant access**. Enter that email, select **Storage Object User** and save.
   This role can delete every version. Soft delete retains deleted versions for
   seven more billable days, even after manual deletion.
4. **Cloud Storage → Settings → Interoperability → Create a key for a service account**.
   Select that account and choose **Create key**.
5. In **Backups → Settings → S3**, enter the bucket name, HMAC access ID and secret.
   Use `https://storage.googleapis.com` and region `auto`. Turn on path-style addressing.
   Wait a minute. Continue to [Test storage](#test-storage).

## Test storage

1. Keep **Encrypt uploads** on and save. Choose **Show recovery key**, then
   download or copy it. Store it outside the server and bucket. Keep older keys for
   older backups. Then choose **I saved it**.
2. On the **Backups** tab, choose **Storage → Test storage**. Wait for the latest
   test to pass.
3. Before scheduling, make an encrypted full backup. Copy its ID from **More actions
   → Details**. **AWS owners** need `s3:ListBucketVersions` and `s3:GetObjectVersion`
   to list and read versions. In a separate owner session, download and
   [restore the three matching files into a closed copy](RECOVERY.md#restore-a-backup).
   The storage test checks only a small file.

**If the test stalls or fails**

- **Queued**. Check the scheduler and maintenance mode.
- **Cleanup failed**. Check delete permission and locks.
- **Other failures**. Check endpoint, region, path style, keys, folder permissions,
  recovery key confirmation and server encryption requirements.

Retest after changing storage, encryption or keys.

### If the AWS server key leaks

[Deactivate the key](https://docs.aws.amazon.com/IAM/latest/UserGuide/access-keys-admin-managed.html)
first. Open `paymenter/INSTALLATION_ID/` in the bucket and turn on
[Show versions](https://docs.aws.amazon.com/AmazonS3/latest/userguide/list-obj-version-enabled-bucket.html).
Use the recorded backup ID. An attacker can replace `lastmanifest.json`.

Skip delete markers. Download the last good versions of `ID.manifest.json`,
`ID.recovery.json.gpg` and `ID.tar.gz.gpg` from before the leak.
Verify all three offline with the saved recovery key.

## Other storage

[Azure Blob Storage](https://learn.microsoft.com/azure/storage/common/storage-migration-target-selection)
has no native S3 interface for Backups.

Already manage storage yourself? Enter your bucket settings and a dedicated key for
listing, reading, writing, deleting by name and multipart uploads (including abort).
