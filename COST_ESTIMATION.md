# Cloud Infrastructure Cost Estimation & Cleanup Protocol

## 📊 Monthly Cost Estimate (AWS us-east-1, Dev Tier)

| Service | Component & Sizing | Unit Cost | Monthly Est. (USD) |
| :--- | :--- | :--- | :--- |
| **AWS EC2** | 1x `t3.medium` (2 vCPU, 4 GiB RAM, 30 GB gp3 SSD) | \$0.0416/hr + \$0.08/GB-mo | ~\$32.50 |
| **AWS ECR** | Container Image Storage & Vulnerability Scans (~10 GB) | \$0.10/GB-mo | ~\$1.00 |
| **AWS VPC** | 1x NAT Gateway (0.045/hr + data processing) | \$0.045/hr | ~\$32.40 |
| **AWS S3 / DynamoDB** | Remote State Storage & Locking | Pay-per-request | ~\$0.25 |
| **Data Transfer** | Outbound Internet egress (< 10 GB) | \$0.09/GB | ~\$0.90 |
| **TOTAL** | | | **~\$67.05 / month** |

> **Cost Optimization Tip**: In development environments, the NAT Gateway can be disabled or provisioned on-demand, reducing monthly costs to **~\$34.65**.

---

## 🧹 Infrastructure Cleanup Protocol

To tear down cloud resources and prevent ongoing charges:

```bash
cd terraform/environments/dev
terraform destroy -auto-approve
```
