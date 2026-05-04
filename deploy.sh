
#!/bin/bash

cd /home/terracore/backend

git pull origin main

docker-compose -f docker-compose.prod.yml down

docker-compose -f docker-compose.prod.yml up -d

