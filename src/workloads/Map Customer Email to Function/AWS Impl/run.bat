@echo off
rem Send one sample customer email to the deployed API (API Gateway -> Lambda -> Bedrock -> SNS).
rem Each call is one Lambda run, one Bedrock Claude 3 Haiku call and one SNS message.
rem The email is read from sample-email.json beside this file: cmd.exe does not treat single
rem quotes as quotes, so JSON typed on the command line is split at every space.
curl -sS -X POST https://002fibh7cg.execute-api.us-east-2.amazonaws.com/emails -H "Content-Type: application/json" --data-binary "@%~dp0sample-email.json"
echo.
