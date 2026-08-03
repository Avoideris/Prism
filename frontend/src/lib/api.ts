import axios from "axios";

/** Axios 实例：统一 baseURL、JWT 注入、错误处理。 */
export const api = axios.create({
  baseURL: "/api/v1",
  timeout: 30000,
});

// 请求拦截：注入 JWT
api.interceptors.request.use((config) => {
  if (typeof window !== "undefined") {
    const token = localStorage.getItem("atp_token");
    if (token) {
      config.headers.Authorization = `Bearer ${token}`;
    }
  }
  return config;
});

// 响应拦截：统一错误处理
api.interceptors.response.use(
  (response) => response.data,
  (error) => {
    if (error.response?.status === 401 && typeof window !== "undefined") {
      localStorage.removeItem("atp_token");
      window.location.href = "/login";
    }
    return Promise.reject(error.response?.data ?? error);
  }
);

export default api;
