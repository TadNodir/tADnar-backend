## tADnar Backend

### Test commands

Resolve a domain:
```
GET /v2/resolve?q=apple.com
```

Resolve a business name:
```
GET /v2/resolve?q=Porsche%20AG
```

Create a V2 job (query-based):
```
POST /jobs
{"query":"Nomad Agro LTD"}
```
