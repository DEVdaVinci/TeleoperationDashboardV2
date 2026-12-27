FROM node:26-slim
WORKDIR /app
COPY package*.json .
RUN npm ci --no-audit --no-fund
COPY . .
RUN npm run build
CMD ["npm","run","dev"]
