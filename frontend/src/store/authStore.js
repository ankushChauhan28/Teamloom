import { create } from 'zustand';
import { api } from '../lib/api';
import { isPaymentPending } from '../lib/billingUtils';

export const useAuthStore = create((set, get) => ({
  user: null,
  accessToken: null,
  isAuthenticated: false,
  isLoading: true,
  directReports: [],

  setAccessToken: (token) => {
    set({
      accessToken: token,
      isAuthenticated: Boolean(get().user && token),
    });
  },

  clearAuth: () => {
    set({
      user: null,
      accessToken: null,
      isAuthenticated: false,
      isLoading: false,
      directReports: [],
    });
  },

  fetchDirectReports: async () => {
    try {
      const res = await api.get('/users/me/reports');
      const reports = (res.data || []).filter(
        (r) =>
          r.is_active !== false &&
          r.invitation_status !== 'PENDING' &&
          r.invitation_status !== 'REVOKED'
      );
      set({ directReports: reports });
      return reports;
    } catch {
      set({ directReports: [] });
      return [];
    }
  },

  login: async (identifier, password, mode) => {
    // 1. Authenticate credentials
    const loginRes = await api.post('/auth/login', { identifier, password, mode });
    const { access_token, must_change_password, user: loginUser } = loginRes.data;

    // 2. Set token in memory temporarily so subsequent calls read it
    set({ accessToken: access_token });

    let userData = loginUser;

    if (!userData) {
      try {
        const userRes = await api.get('/users/me');
        userData = userRes.data;
      } catch (err) {
        if (err.response?.data?.detail === 'password_change_required' || must_change_password) {
          userData = { employee_code: identifier, must_change_password: true };
        } else {
          throw err;
        }
      }
    }

    if (must_change_password !== undefined) {
      userData = { ...userData, must_change_password };
    }

    // Cache direct reports in memory state
    const cachedReports = userData.direct_reports_ids || userData.direct_reports || [];
    userData.direct_reports = cachedReports;

    // Fetch reports FIRST before setting isLoading: false (skip when payment is pending)
    const shouldFetchReports = !userData.must_change_password && !isPaymentPending(userData);
    const reports = shouldFetchReports ? await get().fetchDirectReports() : [];

    set({
      user: userData,
      accessToken: access_token,
      isAuthenticated: true,
      effectiveTier: userData.effective_tier || userData.access_level || 3,
      directReports: reports,
      isLoading: false,
    });

    return userData;
  },

  changePassword: async (currentPassword, newPassword) => {
    const res = await api.post('/auth/change-password', {
      current_password: currentPassword,
      new_password: newPassword,
    });
    // Backend revokes current session on password change; clear client in-memory auth state
    get().clearAuth();
    return res.data;
  },

  logout: async () => {
    try {
      await api.post('/auth/logout');
    } catch {
      // Ignore logout errors, clear client state regardless
    } finally {
      get().clearAuth();
    }
  },

  refreshSession: async () => {
    set({ isLoading: true });
    try {
      // 1. Silent refresh call using httpOnly cookie
      const refreshRes = await api.post('/auth/refresh');
      const token = refreshRes.data.access_token;

      if (!token) {
        get().clearAuth();
        return false;
      }

      set({ accessToken: token });

      // 2. Fetch authenticated user profile
      try {
        const userRes = await api.get('/users/me');
        const userData = userRes.data;

        // Fetch reports FIRST before setting isLoading: false (skip when payment is pending)
        const shouldFetchReports = !userData.must_change_password && !isPaymentPending(userData);
        const reports = shouldFetchReports ? await get().fetchDirectReports() : [];

        set({
          user: userData,
          accessToken: token,
          isAuthenticated: true,
          effectiveTier: userData.effective_tier || userData.access_level || 3,
          directReports: reports,
          isLoading: false,
        });

        return true;
      } catch (userErr) {
        if (userErr.response?.data?.detail === 'password_change_required') {
          set({
            user: { must_change_password: true },
            accessToken: token,
            isAuthenticated: true,
            isLoading: false,
            directReports: [],
          });
          return true;
        }
        throw userErr;
      }
    } catch (err) {
      console.error('[authStore] refreshSession failed with error:', err.response?.status, err.response?.data || err.message);
      get().clearAuth();
      return false;
    }
  },
}));
