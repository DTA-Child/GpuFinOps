# NimbusAI GPU FinOps Optimization — Write-up

## 1. Baseline vs. Optimized

Sau khi chạy toàn bộ pipeline (`python missions/run_all.py`), báo cáo `outputs/report.md` cho thấy:

| Chỉ số | Giá trị |
|---|---|
| **Baseline chi phí hàng tháng** | **$27,133** |
| **Optimized chi phí hàng tháng** | **$13,581** |
| **Tổng tiết kiệm** | **$13,552 (50%)** |
| **$/1M-token baseline** | $6.488 |
| **$/1M-token optimized** | $1.126 |
| **Giảm $/1M-token** | **82.6%** |

Đơn vị `$/1M-token` giảm mạnh hơn nhiều so với tỷ lệ tiết kiệm tổng vì phần lớn chi phí workload (training) được tính theo GPU-giờ và không đi qua hệ thống inference. Điều này nhấn mạnh bài học cốt lõi của lab: **đo hiệu quả bằng đầu ra token, không phải bằng thờ gian GPU chạy**.

## 2. Phân tích từng đòn bẩy tiết kiệm

| Đòn bẩy | Tiết kiệm ($/tháng) | Tỷ trọng | Nhận xét |
|---|---|---|---|
| **Purchasing (spot/reserved)** | **$10,920** | 80.6% | Đòn bẩy lớn nhất. Việc chọn đúng tier theo duty cycle, interruptibility và economics từng GPU type giúp giảm đáng kể. |
| **Inference (cascade/cache/batch)** | $1,212 | 8.9% | Cascade sang model nhỏ, prompt caching và batch API đã cắt 82.6% chi phí inference. |
| **Right-size memory-bound GPUs** | $799 | 5.9% | Dùng MBU và memory bandwidth thay vì chỉ "hạ một tier" giúp tìm GPU thay thế rẻ hơn mà vẫn đáp ứng workload. |
| **Kill idle GPUs** | $600 | 4.4% | `gpu-h100-5` để trống 8 giờ/đêm → lãng phí $600/tháng. |
| **Reasoning traffic cap (50%)** | $21 | 0.2% | Reasoning chỉ chiếm 8.4% request nhưng 16.5% chi phí inference; cắt một nửa giúp tiết kiệm thêm. |

**Đòn bẩy đóng góp nhiều nhất là purchasing**, vì cloud GPU on-demand đắt gấp nhiều lần spot/reserved. Tuy nhiên, **inference optimization** lại là nơi `$/token` cải thiện mạnh nhất, giúp chi phí biên mỗi token rẻ đi gần 6 lần.

## 3. GPU-Util Lie

Hai GPU bị phát hiện:

- **`gpu-h100-4`**: GPU-Util ~98.2% nhưng MFU chỉ ~0.194. Đây là ví dụ điển hình của **GPU-Util lie**: GPU "bận" nhưng thực chất đang memory stall hoặc chờ I/O, không tận dụng được FLOPs.
- **`gpu-a10g-1`**: GPU-Util ~96.9% nhưng MFU ~0.268, cũng nằm trong tình trạng tương tự.

Tác động tài chính: nếu chỉ nhìn `nvidia-smi`, ta tưởng H100 đang chạy hiệu quả, nhưng thực tế đang trả tiền H100 cho ~1/5 hiệu năng FLOPs. Việc right-size `gpu-h100-4` sang A100 và `gpu-a10g-0/1` sang L4 (dựa trên MBU và memory bandwidth) giúp tiết kiệm **$799/tháng** mà vẫn đáp ứng đủ băng thông và bộ nhớ.

## 4. Các phần mở rộng đã thực hiện

### Extension 1 — Cải thiện `recommend_tier()`

Thay vì chỉ dựa vào duty cycle, hàm `recommend_tier()` trong `finops/pricing.py` giờ đã:

- Nhận thêm `gpu_type`, `job_days` và `prices`.
- Sử dụng tỷ lệ gián đoạn theo từng GPU type (H100 thấp hơn A10G/L4).
- So sánh chi phí thực tế của on-demand / spot (có tính rework + checkpoint overhead) / reserved-1yr / reserved-3yr, chọn rẻ nhất.

Kết quả: `job-train-llm` (H100, 20h/ngày) từ **spot** chuyển sang **reserved 3yr** vì reserved $1.40/GPU-h rẻ hơn effective spot ~$1.57/GPU-h. Purchasing savings tăng từ **39.1% lên 42.5%**.

### Extension 2 — Right-sizing theo MBU

Trong `missions/m1_efficiency_audit.py`, thay vì "hạ một tier cứng nhắc", code giờ:

- Tính `avg_mem_used_gb` và `achieved_bw_tbs` cho từng GPU.
- Xác định GPU memory-bound (MBU < 0.35).
- Tìm GPU thay thế rẻ hơn phải thỏa mãn: `peak_bw_tbs ≥ 1.1 × achieved_bw` và `hbm_gb ≥ 1.1 × avg_mem_used`.

Kết quả tìm được 3 ứng viên:

- `gpu-h100-4` → A100: tiết kiệm $511/tháng.
- `gpu-a10g-0` → L4: tiết kiệm $144/tháng.
- `gpu-a10g-1` → L4: tiết kiệm $144/tháng.

Tổng right-size savings tăng từ **$655 lên $799/tháng**.

### Extension 4 — Ngân sách Reasoning

Trong `missions/m2_inference_levers.py`, đã tách riêng chi phí của request `is_reasoning=1`:

- Reasoning chiếm **8.4% request** nhưng **16.5% chi phí inference optimized**.
- Trong `missions/m5_report.py`, thêm đòn bẩy **Reasoning traffic cap (50%)**, giả định triển khai routing rule chỉ dùng reasoning khi task đủ phức tạp.

Điều này tiết kiệm thêm **$21/tháng**, đồng thờ giảm đáng kể energy/carbon vì reasoning tiêu thụ năng lượng gấp ~80× query thường.

## 5. Khuyến nghị 3 hành động đầu tiên cho NimbusAI

Nếu là FinOps lead, tôi sẽ làm theo thứ tự ROI và rủi ro:

1. **Audit & kill idle + GPU-Util lie ngay trong tuần đầu**  
   Đây là "low-hanging fruit": tắt GPU không dùng (`gpu-h100-5`) và right-size các GPU memory-bound đã xác định. Không cần thay đổi architecture, chỉ cần quan sát DCGM telemetry và resize instance.

2. **Triển khai model cascade + prompt caching + batch API cho inference**  
   Đây là đòn bẩy giảm `$/token` mạnh nhất (82.6%). Cần xây dựng router để tự động chọn model nhỏ cho request đơn giản, bật prompt caching cho system prompt, và đẩy eval/nightly-eval vào batch pipeline.

3. **Tối ưu purchasing policy theo workload profile**  
   Thay vì mua on-demand mặc định, áp dụng reserved cho steady high-duty jobs, spot + checkpoint cho interruptible jobs, và tính toán effective cost theo từng GPU type. Cần theo dõi tỷ lệ gián đoạn spot thực tế để tái đánh giá hàng tháng.

---

*Các số liệu trong bài viết này khớp với `outputs/report.md` được sinh bởi `python missions/run_all.py` với dữ liệu seed=25.*
