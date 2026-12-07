// craco 配置：开发服务器代理 /api 到后端（避免跨域，无需额外 CORS 配置）
module.exports = {
  devServer: {
    proxy: {
      "/api": {
        target: "http://localhost:8000",
        changeOrigin: true,
      },
    },
  },
};
