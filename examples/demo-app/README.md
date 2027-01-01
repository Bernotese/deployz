# Demo app

Test object for deployz. Defects are switched on with `DEMO_BUGS` (comma-separated list):

| Value | Defect | Exercises |
|---|---|---|
| `delete` | deletes the wrong entry | agent test |
| `count` | counter is one too low | agent test |
| `about` | link leads to a 404 | agent test |
| `empty` | accepts empty todos | agent test |
| `crash` | 500 for titles over 50 characters | logs, PROD monitoring |
| `unhealthy` | health check fails | abort and rollback |

```sh
docker build -t demo .
docker run --rm -p 8000:8000 -e DEMO_BUGS=delete,count demo
```
