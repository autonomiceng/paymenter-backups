# Set up a private backup bucket

| Provider | Endpoint | Region | Path-style addressing | Can a stolen key erase all copies here? |
| --- | --- | --- | --- | --- |
| [AWS S3](#aws-s3) | Leave empty | Bucket region, e.g. `us-west-2` | Off | No. An owner can recover hidden or overwritten copies for 30 days. |
| [Cloudflare R2](#cloudflare-r2) | `https://ACCOUNT_ID.r2.cloudflarestorage.com` | `auto` | On | Yes. No version history. |
| [Backblaze B2](#backblaze-b2) | `https://s3.REGION.backblazeb2.com` | From the endpoint, e.g. `us-west-004` | On | Assume yes. A key with `deleteFiles` can erase versions. |
| [Google Cloud Storage](#google-cloud-storage) | `https://storage.googleapis.com` | `auto` | On | No. Soft delete gives the owner seven days even if the key deletes all versions. |

[Azure Blob Storage](https://learn.microsoft.com/azure/storage/common/storage-migration-target-selection) has no native S3 interface for Backups.

The table assumes the settings below. **We haven't tried these four services live.**
Our tests use a local S3 server. Keep a separate copy outside the server key's reach.

Use one private bucket per installation. Choose a unique name with lowercase letters,
digits and hyphens. Save [local settings](INSTALL.md#data-folder-and-first-save) once,
leaving schedules off. In **System → Backups → Settings → S3**, turn on **Upload to S3**,
keep **Folder in bucket** set to `paymenter` and use the row above. Enter the bucket
name separately from the endpoint. Leave **Session token** empty for these keys.
Follow your provider’s steps, then [test storage](#test-storage).

Already manage storage yourself? Backups needs only the bucket settings and a dedicated
key for listing, reading, writing, deleting by name and multipart uploads (including abort).

## AWS S3

1. In [S3 → General purpose buckets](https://docs.aws.amazon.com/AmazonS3/latest/userguide/create-bucket-overview.html),
   choose **Create bucket**. Pick a region and name. Keep ACLs disabled, all public
   access blocked and default encryption set to SSE-S3. Enable **Bucket Versioning**
   and choose **Create bucket**.
2. Open the bucket → [Management → Create lifecycle rule](https://docs.aws.amazon.com/AmazonS3/latest/userguide/how-to-set-lifecycle-configuration-intro.html).
   Name it `old-versions`, select all objects and acknowledge the scope. Choose
   **Permanently delete noncurrent versions of objects** after **30** days. Leave
   the number of newer versions blank. Clean up incomplete multipart uploads after
   **7** days. Leave current versions alone. Choose **Create rule**.
3. In [IAM → Users → Create user](https://docs.aws.amazon.com/IAM/latest/UserGuide/getting-started-workloads.html),
   name a new user. Leave console access off, skip groups and other permissions,
   then choose **Create user**. Open that user → [Permissions → Add permissions → Create inline policy](https://docs.aws.amazon.com/IAM/latest/UserGuide/access_policies_manage-attach-detach.html)
   → **JSON**. Paste the policy below. Replace `BUCKET_NAME` twice with your bucket name.
   Replace `INSTALLATION_ID` with the ID in **Backups → Help → Restoring**.
   Choose **Next**, name the policy `Backups` and choose **Create policy**.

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

4. In [Security credentials → Create access key](https://docs.aws.amazon.com/IAM/latest/UserGuide/access-keys-admin-managed.html),
   choose **Other → Next → Create access key**. Copy the access key ID and secret
   straight into Backups. Leave **Endpoint** blank, use the bucket’s region code
   and keep path-style addressing off.
   [Wait 15 minutes](https://docs.aws.amazon.com/AmazonS3/latest/userguide/manage-versioning-examples.html)
   after enabling versioning before the first test.

[Listing](https://docs.aws.amazon.com/AmazonS3/latest/API/API_GetObject.html) lets Backups
distinguish missing files from denied reads. The key can see names across this bucket.
[Object access](https://docs.aws.amazon.com/AmazonS3/latest/userguide/using-with-s3-policy-actions.html)
covers only this installation. Give a new installation ID its own grant.
The key cannot change the bucket policy, versioning or lifecycle rules, or erase
a specific version. Before uploading, check the saved permissions and bucket settings.

## Cloudflare R2

1. Open [R2 Object Storage → Overview → Create bucket](https://developers.cloudflare.com/r2/reference/data-location/).
   Name it, leave location **Automatic** and choose **Create bucket**.
   Keep [public access](https://developers.cloudflare.com/r2/buckets/public-buckets/) off,
   including custom domains and `r2.dev`.
2. Keep [bucket locks](https://developers.cloudflare.com/r2/buckets/bucket-locks/) off the
   backup folder. A lock blocks removal of the test file, cleanup of old copies and
   replacement of `lastmanifest.json` on subsequent uploads. R2 has
   [no S3 versioning](https://developers.cloudflare.com/r2/api/s3/api/).
   A deleted or overwritten file has no previous version to recover here.
3. From **Overview → Account Details → API Tokens → Manage**, choose
   [Create Account API token](https://developers.cloudflare.com/r2/api/tokens/).
   Select **Object Read & Write**, limit it to this bucket and create the token.
4. Copy the **Access Key ID** and **Secret Access Key** into Backups. Use the S3
   endpoint shown with the keys, including the jurisdiction if applicable.
   Set region to `auto` and turn [path-style addressing](https://developers.cloudflare.com/r2/api/s3/presigned-urls/) on.

## Backblaze B2

1. In [B2 Cloud Storage → Buckets → Create a Bucket](https://www.backblaze.com/docs/cloud-storage-create-and-manage-buckets),
   enter a name, select **Private** and choose **Create a Bucket**. Copy **Endpoint**.
2. B2 keeps versions by default. Under [Lifecycle Settings](https://www.backblaze.com/docs/cloud-storage-lifecycle-rules),
   choose **Keep prior versions** for **30** days and save.
   [Deleting by name](https://www.backblaze.com/apidocs/s3-delete-object) hides the file.
   A key with [deleteFiles](https://www.backblaze.com/docs/cloud-storage-s3-compatible-app-keys)
   can permanently delete individual versions sooner.
3. Open [Application Keys → Add a New Application Key](https://www.backblaze.com/docs/cloud-storage-create-and-manage-app-keys).
   Name it, allow only this bucket and select **Read and Write**. Leave listing all
   bucket names off. Choose **Create New Key**.
4. In Backups use [keyID and applicationKey](https://www.backblaze.com/docs/cloud-storage-get-started-with-a-backblaze-integration)
   as the ID and secret. Add `https://` to the [endpoint](https://www.backblaze.com/apidocs/introduction-to-the-s3-compatible-api)
   if missing. Enter the part between `s3.` and `.backblazeb2.com` as the region.
   Turn [path-style addressing](https://www.backblaze.com/docs/cloud-storage-buckets) on.

## Google Cloud Storage

1. In [Cloud Storage → Buckets → Create](https://docs.cloud.google.com/storage/docs/creating-buckets),
   name the bucket and choose a location. Select **Prevent public access** and
   **Uniform** access. Set **Soft delete** to **7 days** and choose **Create**.
2. Open the bucket → [Protection → Object versioning](https://docs.cloud.google.com/storage/docs/using-object-versioning).
   Click its status, enable it, skip the suggested rules and confirm.
   Under [Lifecycle → Add a rule](https://docs.cloud.google.com/storage/docs/managing-lifecycles)
   choose **Delete object → Continue**, then [Days since becoming noncurrent](https://docs.cloud.google.com/storage/docs/lifecycle-configurations)
   **30** and **Continue → Create**. Avoid an age rule on live backups. [Soft delete](https://docs.cloud.google.com/storage/docs/soft-delete)
   holds deleted versions for another seven billable days, even after manual deletion.
3. In [IAM & Admin → Service Accounts → Create service account](https://docs.cloud.google.com/iam/docs/service-accounts-create),
   enter a name, skip project roles and choose **Done**. Copy its email.
   Open this bucket → [Permissions → Grant access](https://docs.cloud.google.com/storage/docs/access-control/using-iam-permissions).
   Enter that email, select [Storage Object User](https://docs.cloud.google.com/storage/docs/access-control/iam-roles)
   and save.
4. Open [Cloud Storage → Settings → Interoperability](https://docs.cloud.google.com/storage/docs/authentication/managing-hmackeys).
   Choose **Create a key for a service account**, select that account and click **Create key**.
   Copy the HMAC access ID and secret into Backups. Use the [S3-compatible endpoint and region](https://docs.cloud.google.com/storage/docs/aws-simple-migration)
   in the table and turn [path-style addressing](https://docs.cloud.google.com/storage/docs/xml-api/overview)
   on. Give the key a minute to work.

## Test storage

1. Keep **Encrypt backups in S3** on and save. Choose **Download recovery key**.
   Store it safely outside the server and bucket. Choose **I saved it**, check the
   box and confirm. Keep every previous recovery key for older backups.
2. On the **Backups** tab under **Storage**, choose **Test storage** and wait for
   the latest test to pass. It writes, reads, decrypts and removes a small file.
   The [command line](CLI.md) equivalent is `destination-test`. If queued, check
   the scheduler and maintenance mode. If the test fails, check the endpoint, region,
   path style, keys and folder permissions. A cleanup failure usually means a
   missing delete grant or a lock. Check the recovery key confirmation and server
   encryption requirements too. Retest after changing storage, encryption or keys.
3. Before scheduling, make a real encrypted full backup. Record its ID from **More
   actions → Details**. In a separate owner session, verify that you can download
   and [recover the three matching files offline](RECOVERY.md#encrypted-recovery-on-a-fresh-machine).
   A successful storage test alone cannot prove recovery.

**On AWS**, check owner access to [list and read versions](https://docs.aws.amazon.com/AmazonS3/latest/userguide/using-with-s3-policy-actions.html)
(`s3:ListBucketVersions` and `s3:GetObjectVersion`).
If the server key leaks, [deactivate it](https://docs.aws.amazon.com/IAM/latest/UserGuide/access-keys-admin-managed.html)
first. In the bucket, open `paymenter/INSTALLATION_ID/` and turn on
[Show versions](https://docs.aws.amazon.com/AmazonS3/latest/userguide/list-obj-version-enabled-bucket.html).
For the same known backup ID, [download](https://docs.aws.amazon.com/AmazonS3/latest/userguide/RestoringPreviousVersions.html)
the last good versions of `ID.manifest.json`, `ID.recovery.json.gpg` and `ID.tar.gz.gpg`
from before the incident. Skip delete markers. Verify all three offline with the saved
recovery key. A stolen key can also replace `lastmanifest.json`.
