// 仅用于界面显示。请求中的受理事项、地域和部门编码保持原值。
const labels = new Map([
  ["wuhu", "芜湖市"],
  ["wuhu-policy", "芜湖政策咨询"],
  ["general-policy", "综合政策咨询"],
  ["policy-consultation", "政策咨询"],
  ["hotline-center", "热线中心"],
  ["local-startup-check", "本机联调事项"],
  ["policy_admin", "政策上传员"],
  ["policy_reviewer", "政策审核员"],
  ["hotline_operator", "热线坐席"],
]);

export function hotlineLabel(code: string) {
  return labels.get(code) ?? code;
}

export function matterLabel(item: { id: string; matter_code: string }) {
  return labels.get(item.id) ?? hotlineLabel(item.matter_code);
}
