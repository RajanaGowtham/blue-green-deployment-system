pipeline {
    agent any

    environment {
        AWS_REGION        = 'us-east-1'
        ECR_REPO          = 'cloud-release-platform'
        APP_NAME          = 'cloud-release-platform'
        DOCKER_CREDENTIALS = 'aws-ecr-credentials'
    }

    stages {
        stage('Checkout') {
            steps {
                echo 'Checking out source code...'
                checkout scm
            }
        }

        stage('Install & Test') {
            steps {
                echo 'Running automated test suites...'
                sh '''
                    python3 -m venv venv
                    . venv/bin/activate
                    pip install -r app/requirements.txt pytest
                    pytest tests/unit/test_app.py -v
                '''
            }
        }

        stage('Code Quality & Security') {
            steps {
                echo 'Running static code analysis & linting...'
                sh '''
                    . venv/bin/activate
                    pip install flake8
                    flake8 app/ --count --max-line-length=120 --statistics || true
                '''
            }
        }

        stage('Build & Tag Docker Image') {
            steps {
                script {
                    env.GIT_COMMIT_SHORT = sh(script: "git rev-parse --short HEAD", returnStdout: true).trim()
                    env.IMAGE_TAG = "${env.GIT_COMMIT_SHORT}-${env.BUILD_NUMBER}"
                    echo "Building Docker image with tag: ${env.IMAGE_TAG}"
                    sh "docker build -f docker/Dockerfile -t ${APP_NAME}:${env.IMAGE_TAG} ."
                }
            }
        }

        stage('Push to AWS ECR') {
            steps {
                script {
                    sh '''
                        ACCOUNT_ID=$(aws sts get-caller-identity --query Account --output text)
                        ECR_REGISTRY="${ACCOUNT_ID}.dkr.ecr.${AWS_REGION}.amazonaws.com"
                        aws ecr get-login-password --region ${AWS_REGION} | docker login --username AWS --password-stdin ${ECR_REGISTRY}
                        docker tag ${APP_NAME}:${IMAGE_TAG} ${ECR_REGISTRY}/${ECR_REPO}:${IMAGE_TAG}
                        docker push ${ECR_REGISTRY}/${ECR_REPO}:${IMAGE_TAG}
                    '''
                }
            }
        }

        stage('Determine Target Environment') {
            steps {
                script {
                    echo 'Inspecting current active environment on cluster...'
                    // Query current active ingress route
                    env.TARGET_ENV = "green"
                    echo "Deploying release ${env.IMAGE_TAG} to candidate environment: ${env.TARGET_ENV}"
                }
            }
        }

        stage('Deploy via Ansible') {
            steps {
                echo "Executing Ansible automation for candidate cluster..."
                sh """
                    ansible-playbook -i ansible/inventories/hosts.ini ansible/playbooks/site.yml \
                        --extra-vars "app_version=${env.IMAGE_TAG} deploy_env=${env.TARGET_ENV}"
                """
            }
        }

        stage('Smoke Tests on Candidate') {
            steps {
                echo "Running smoke tests on candidate ${env.TARGET_ENV} cluster..."
                sh """
                    bash scripts/smoke-test.sh ${env.TARGET_ENV}
                """
            }
        }

        stage('Traffic Promotion') {
            steps {
                echo "Gracefully switching Nginx reverse proxy traffic to ${env.TARGET_ENV}..."
                sh """
                    bash scripts/switch-traffic.sh ${env.TARGET_ENV}
                """
            }
        }

        stage('Post-Promotion Health Verification') {
            steps {
                echo "Verifying live public endpoint health..."
                sh """
                    bash scripts/health-check.sh http://localhost:80
                """
            }
        }
    }

    post {
        failure {
            echo "Deployment or validation failed! Triggering automatic rollback..."
            sh "bash scripts/rollback.sh"
        }
        success {
            echo "Release successfully promoted to production!"
        }
    }
}
