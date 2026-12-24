import { useEffect } from 'react';
import { history } from 'umi';

/**
 * 兼容旧版 /datasets 入口，统一跳转到拆分后的「业务管理 / 订单管理」页面。
 */
export default function LegacyDatasetsRedirectPage() {
  useEffect(() => {
    history.replace('/business/orders');
  }, []);
  return null;
}
