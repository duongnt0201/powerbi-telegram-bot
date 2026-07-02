# Power BI structure grouped by workspace and dataset
# Used by the Telegram bot to find and refresh reports
# This is a sample configuration file with mock IDs for demonstration purposes.

PBI_WORKSPACES = [
    {
        'workspace_id': '11111111-2222-3333-4444-555555555555',
        'workspace_name': '0A.Finance & BOD Reports',
        'datasets': [
            {
                'id': 'aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee',
                'name': 'Revenue Dashboard Daily',
                'report_id': '0A.0.1'
            },
            {
                'id': 'ffffffff-gggg-hhhh-iiii-jjjjjjjjjjjj',
                'name': 'BOD CAC & LTV Analysis',
                'report_id': '0A.0.2'
            }
        ],
        'allowed_users': []  # Restrict to specific Telegram Chat/User IDs if needed, e.g. [12345678]
    },
    {
        'workspace_id': '66666666-7777-8888-9999-000000000000',
        'workspace_name': '1A.Sales & Marketing',
        'datasets': [
            {
                'id': 'kkkkkkkk-llll-mmmm-nnnn-oooooooooooo',
                'name': 'Marketing Campaign Performance',
                'report_id': '1A.0.1'
            },
            {
                'id': 'pppppppp-qqqq-rrrr-ssss-tttttttttttt',
                'name': 'Sales Daily Conversion Rate',
                'report_id': '1A.0.2'
            }
        ],
        'allowed_users': []
    }
]
