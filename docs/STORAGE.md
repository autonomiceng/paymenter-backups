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
3. Use one private bucket per installation. Choose a unique name using lowercase
   letters, digits and hyphens. Enter it separately from the endpoint. Open your
   provider’s console in another tab.

[AWS S3](#aws-s3) · [Cloudflare R2](#cloudflare-r2) · [Backblaze B2](#backblaze-b2) · [Google Cloud Storage](#google-cloud-storage)

## AWS S3

1. **S3 → General purpose buckets → Create bucket**. Name it, choose a region and
   note its code. Keep ACLs disabled, public access blocked and SSE-S3 encryption.
   Enable **Bucket Versioning** and choose **Create bucket**.
   [Wait 15 minutes](https://docs.aws.amazon.com/AmazonS3/latest/userguide/manage-versioning-examples.html)
   before testing. Continue setup now.
2. Open the bucket → **Management → Create lifecycle rule**. Name it `old-versions`.
   Select all objects and acknowledge. **Permanently delete noncurrent versions of
   objects** after **30 days**. Leave newer version count blank. Keep current versions.
   Clean up incomplete multipart uploads after **7 days**. Choose **Create rule**.
3. **IAM → Users → Create user**. Name the user. Skip console access, groups and
   permissions. Choose **Create user**.
4. Copy your installation ID from **Backups → Help → Restoring**. Open the IAM user
   → **Permissions → Add permissions → Create inline policy → JSON**. Paste the
   policy. Replace `BUCKET_NAME` twice with your bucket name and `INSTALLATION_ID`
   with your ID.

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Effect": "Allow",
      "Action": "s3:ListBucket",
      "Resource": "arn:aws:s3:::BUCKET_NAME"
    },
    {
      "Effect": "Allow",
      "Action": ["s3:GetObject", "s3:PutObject", "s3:AbortMultipartUpload", "s3:DeleteObject"],
      "Resource": "arn:aws:s3:::BUCKET_NAME/paymenter/INSTALLATION_ID/*"
    }
  ]
}
```

Choose **Next**. Name it `Backups`. Choose **Create policy**.

This key can list names throughout the bucket but can read and change files only
under this installation ID. It cannot erase specific versions or change bucket
policy, versioning or lifecycle rules. Each new installation ID needs its own grant.

5. Check the saved permissions and bucket settings. On the IAM user, choose
   **Security credentials → Create access key → Other → Next → Create access key**.
6. In **Backups → Settings → S3**, enter the access key ID, secret, bucket name and
   region code (e.g. `us-west-2`). Leave **Endpoint** blank and path-style addressing
   off. Continue to [Test storage](#test-storage).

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

1. Keep **Encrypt backups in S3** on and save. Choose **Show recovery key**, then
   download or copy it. Store it outside the server and bucket. Keep older keys for
   older backups. Then choose **I saved it**.
2. On the **Backups** tab, choose **Storage → Test storage**. Wait for the latest
   test to pass.
3. Before scheduling, make an encrypted full backup. Copy its ID from **More actions
   → Details**. **AWS owners** need `s3:ListBucketVersions` and `s3:GetObjectVersion`
   to list and read versions. In a separate owner session, download and
   [recover the three matching files offline](RECOVERY.md#encrypted-recovery-on-a-fresh-machine).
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
