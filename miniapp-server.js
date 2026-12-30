const http = require('http');
const fs = require('fs');
const path = require('path');

const root = path.join(__dirname, 'webapp');
const port = Number(process.env.PORT || 3000);

const server = http.createServer((req, res) => {
  const pathname = decodeURIComponent((req.url || '/').split('?')[0]);

  if (pathname === '/health') {
    res.writeHead(200, { 'Content-Type': 'text/plain; charset=utf-8' });
    return res.end('Empire Swarovski Mini App OK');
  }

  const relative = pathname === '/' ? 'index.html' : pathname.replace(/^\\/+/, '');
  const file = path.resolve(root, relative);

  if (!file.startsWith(root + path.sep) && file !== path.join(root, 'index.html')) {
    res.writeHead(403);
    return res.end('Forbidden');
  }

  fs.readFile(file, (err, data) => {
    if (err) {
      res.writeHead(404, { 'Content-Type': 'text/plain; charset=utf-8' });
      return res.end('Not found');
    }

    const type = file.endsWith('.html') ? 'text/html; charset=utf-8'
      : file.endsWith('.css') ? 'text/css; charset=utf-8'
      : file.endsWith('.js') ? 'application/javascript; charset=utf-8'
      : file.endsWith('.json') ? 'application/json; charset=utf-8'
      : 'application/octet-stream';

    res.writeHead(200, { 'Content-Type': type, 'Cache-Control': 'no-cache' });
    res.end(data);
  });
});

server.listen(port, '0.0.0.0', () => {
  console.log('Empire Swarovski Mini App listening on 0.0.0.0:' + port);
});

server.on('error', (err) => {
  console.error('Mini App server error:', err);
  process.exit(1);
});
