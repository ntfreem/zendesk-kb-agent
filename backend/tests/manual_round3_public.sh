#!/bin/bash
# Round 3 public-URL checks: auth (401/200), raw Zendesk ticket -> 424 not 422, docs disabled, CORS
U=$(grep REACT_APP_BACKEND_URL /app/frontend/.env | cut -d= -f2 | tr -d "\"")
K=$(grep TICKET_AGENT_ACCESS_KEY /app/backend/.env | cut -d= -f2 | tr -d "\"")
c() { curl -s -H "X-Forwarded-For: ${XFF:-203.0.113.7}" -o /tmp/out -w "%{http_code}" "$@"; }
echo "== no key =="
for p in "/api/health" "/api/samples" "/api/runs" "/api/runs/x" "/api/kb/status?instance_id=demo" "/api/kb/entries?instance_id=demo"; do echo "$p $(c "$U$p")"; done
echo "POST analyze $(c -X POST -H 'Content-Type: application/json' -d '{}' $U/api/analyze)"
echo "POST kb/search $(c -X POST -H 'Content-Type: application/json' -d '{}' $U/api/kb/search)"
echo "wrong bearer $(c -H 'Authorization: Bearer wrongwrongwrongwrongwrongwrongwrong' $U/api/health)"
echo "wrong x-access-key $(c -H 'X-Access-Key: nope' $U/api/health)"
echo "== with key =="
for p in "/api/health" "/api/samples" "/api/runs" "/api/kb/status?instance_id=demo" "/api/kb/entries?instance_id=demo"; do echo "$p $(c -H "X-Access-Key: $K" "$U$p")"; done
echo "bearer health $(c -H "Authorization: Bearer $K" $U/api/health)"
echo "runs/unknown $(c -H "X-Access-Key: $K" $U/api/runs/nonexistent-id)"
echo "kb/search $(c -X POST -H "X-Access-Key: $K" -H 'Content-Type: application/json' -d '{"instance_id":"demo","query":"staking rewards"}' $U/api/kb/search)"
echo "== docs =="
echo "/docs $(c $U/docs) /openapi.json $(c $U/openapi.json) /api/docs $(c -H "X-Access-Key: $K" $U/api/docs) /api/openapi.json $(c -H "X-Access-Key: $K" $U/api/openapi.json)"
echo "== raw zendesk analyze dry_run =="
cat > /tmp/zd.json <<'EOF'
{"instance_id":"demo","dry_run":true,"ticket":{"id":98765,"subject":"TEST_ Missing deposit","status":"open","requester_id":111,"description":null,"via":{"channel":"web"},"tags":["deposit"],"custom_fields":[{"id":1,"value":null}],
"comments":[{"id":1,"type":"Comment","author_id":111,"created_at":"2026-12-01T10:00:00Z","public":true,"body":"My deposit is missing. tx 0x1234567890abcdef1234567890abcdef1234567890abcdef","html_body":"<p>My deposit</p>","plain_body":"My deposit is missing","via":{"channel":"web","source":{"from":{},"to":{}}},"metadata":{"system":{"client":"Mozilla"},"custom":{}},"audit_id":555,
"attachments":[{"id":42,"file_name":"shot.png","content_url":"https://example.zendesk.com/attachments/42","content_type":"image/png","size":12345,"thumbnails":[],"inline":false,"deleted":false,"mapped_content_url":"x","malware_scan_result":"malware_not_found"}]},
{"id":2,"author_id":222,"created_at":"2026-12-01T11:00:00Z","public":false,"body":"Internal note","html_body":null,"plain_body":null,"attachments":[]}]}}
EOF
echo "analyze $(c -X POST -H "X-Access-Key: $K" -H 'Content-Type: application/json' -d @/tmp/zd.json $U/api/analyze)"; cat /tmp/out; echo
echo "== CORS =="
curl -s -o /dev/null -D - -X OPTIONS -H "Origin: https://evil.example.com" -H "Access-Control-Request-Method: POST" -H "Access-Control-Request-Headers: X-Access-Key" $U/api/health | grep -i -E "^HTTP|access-control"
curl -s -o /dev/null -D - -X OPTIONS -H "Origin: $U" -H "Access-Control-Request-Method: POST" -H "Access-Control-Request-Headers: X-Access-Key" $U/api/health | grep -i -E "^HTTP|access-control"
