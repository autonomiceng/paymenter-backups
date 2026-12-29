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
