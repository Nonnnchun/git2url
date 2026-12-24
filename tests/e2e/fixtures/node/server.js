require("http").createServer((_, res) => res.end("hello from node")).listen(process.env.PORT);
