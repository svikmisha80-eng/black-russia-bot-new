FROM node:20-alpine
WORKDIR /app
COPY package.json ./
COPY miniapp-server.js ./
COPY webapp ./webapp
ENV NODE_ENV=production
EXPOSE 3000
CMD ["npm", "start"]
